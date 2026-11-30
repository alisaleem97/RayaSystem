# routes/whatsapp_notifier.py
# Background WhatsApp Group Notification Engine
# Checks every 15 minutes for patients stuck in Pending (>2h) or Authorize (>5m)
# and sends a one-time notification to the configured WhatsApp group.

import traceback
from datetime import datetime, timedelta
from sqlmodel import Session, select
from sqlalchemy.orm import selectinload
import requests
import json
import asyncio

from database import engine
from models import LabInfo, PatientVisit, Order, Result, Patient, WhatsAppNotificationLog
from routes.whatsapp_utils import send_whatsapp_text


def check_and_notify():
    """
    Main notification check — called by scheduled loop every 15 minutes.
    Scans today's visits for:
      1. Pending status for > 2 hours → send Arabic notification
      2. Authorize status for > 5 minutes → send Arabic notification
    Each notification is sent ONCE per visit per type (tracked in whatsapp_notification_log).
    """
    try:
        with Session(engine) as session:
            # 1. Load lab info & check if notifications are enabled
            lab_info = session.exec(select(LabInfo).limit(1)).first()
            if not lab_info:
                return
            if not getattr(lab_info, 'whatsapp_notify_enabled', False):
                return
            if not getattr(lab_info, 'whatsapp_group_id', None) or not lab_info.whatsapp_group_id.strip():
                return
            if not getattr(lab_info, 'whatsapp_api', None) or not getattr(lab_info, 'whatsapp_token', None):
                return

            group_id = lab_info.whatsapp_group_id.strip()
            lab_name = lab_info.lab_name or "المختبر"

            # Build lab_info dict for send_whatsapp_text
            lab_info_dict = {
                "whatsapp_api": lab_info.whatsapp_api,
                "whatsapp_token": lab_info.whatsapp_token,
            }

            now = datetime.now()
            today_str = now.strftime('%Y-%m-%d')

            # 2. Load today's visits with orders and results
            visits = session.exec(
                select(PatientVisit).options(
                    selectinload(PatientVisit.patient),
                    selectinload(PatientVisit.orders).selectinload(Order.result)
                ).where(
                    PatientVisit.visit_date >= today_str,
                    PatientVisit.visit_date <= f"{today_str} 23:59:59"
                )
            ).all()

            # 3. Load existing notification logs for today to skip already-notified
            existing_logs = session.exec(
                select(WhatsAppNotificationLog).where(
                    WhatsAppNotificationLog.sent_at >= today_str
                )
            ).all()
            notified_set = {(log.visit_id, log.notification_type) for log in existing_logs}

            pending_2h_threshold = now - timedelta(hours=2)
            authorize_5m_threshold = now - timedelta(minutes=5)

            notifications_to_send = []

            for visit in visits:
                if not visit.orders or not visit.patient:
                    continue

                patient_name = visit.patient.full_name
                visit_id = visit.id
                total_orders = len(visit.orders)
                if total_orders == 0:
                    continue

                # Determine visit status (same logic as call_centre.py)
                has_pending = False
                all_authorized = True
                all_double_auth = True
                earliest_authorize_at = None

                for order in visit.orders:
                    res = order.result
                    if not res or not res.authorized:
                        has_pending = True
                        all_authorized = False
                        all_double_auth = False
                    else:
                        is_da = getattr(res, 'double_authorized', getattr(res, 'is_double_authorized', False))
                        if not is_da:
                            all_double_auth = False
                            # Track when this was authorized (for the 5-minute check)
                            if res.authorized_at:
                                if earliest_authorize_at is None or res.authorized_at < earliest_authorize_at:
                                    earliest_authorize_at = res.authorized_at

                # Check 1: Pending for > 2 hours
                if has_pending and visit.visit_date and visit.visit_date <= pending_2h_threshold:
                    if (visit_id, "pending_2h") not in notified_set:
                        msg = (
                            f"مرحبا، مرت اكثر من ساعتين ولا تزال نتائج المراجع "
                            f"( {patient_name} ) "
                            f"غير مكتملة في ({lab_name})"
                        )
                        notifications_to_send.append((visit_id, "pending_2h", msg))

                # Check 2: Authorize (not double auth) for > 5 minutes
                if all_authorized and not all_double_auth and not has_pending:
                    if earliest_authorize_at and earliest_authorize_at <= authorize_5m_threshold:
                        if (visit_id, "authorize_5m") not in notified_set:
                            msg = (
                                f"مرحبا، لا تزال حالة المراجع "
                                f"( {patient_name} ) "
                                f"اثرايز ، يرجى اعطاء دبل اثرايز\n"
                                f"في ( {lab_name} )"
                            )
                            notifications_to_send.append((visit_id, "authorize_5m", msg))

            # 4. Send notifications
            for visit_id, notif_type, message in notifications_to_send:
                try:
                    result = send_whatsapp_text(group_id, message, lab_info_dict)
                    status = result.get("status", "unknown")

                    if status == "queued":
                        # Log successful notification
                        log_entry = WhatsAppNotificationLog(
                            visit_id=visit_id,
                            notification_type=notif_type,
                            sent_at=datetime.now()
                        )
                        session.add(log_entry)
                        print(f"✅ WhatsApp group notification queued: {notif_type} for visit {visit_id}")
                    else:
                        print(f"⚠️ WhatsApp group notification failed for visit {visit_id}: {result}")

                except Exception as e:
                    print(f"❌ Error sending WhatsApp group notification for visit {visit_id}: {e}")
                    traceback.print_exc()

            if notifications_to_send:
                session.commit()
                print(f"📤 Sent {len(notifications_to_send)} WhatsApp group notification(s)")
            else:
                pass

    except Exception as e:
        print(f"❌ WhatsApp notifier error: {e}")
        traceback.print_exc()

def process_whatsapp_queue():
    """
    Background worker that polls the WhatsAppQueue and sends pending messages.
    Deletes the payload if it fails completely (to save space), but leaves the row.
    If success, it marks status as 'sent' and saves the Meta message ID.
    """
    try:
        from app.models.lab import WhatsAppQueue
        with Session(engine) as session:
            # Get LabInfo for credentials
            lab_info = session.exec(select(LabInfo).limit(1)).first()
            if not lab_info or not getattr(lab_info, 'whatsapp_api', None) or not getattr(lab_info, 'whatsapp_token', None):
                return

            instance_id = lab_info.whatsapp_api.strip()
            token = lab_info.whatsapp_token.strip()

            pending_items = session.exec(
                select(WhatsAppQueue)
                .where(WhatsAppQueue.status == "pending")
                .where(WhatsAppQueue.retries < 3)
                .order_by(WhatsAppQueue.created_at.asc())
                .limit(10)
            ).all()

            for item in pending_items:
                try:
                    payload_dict = json.loads(item.payload)
                    msg_type = payload_dict.get("type")
                    
                    if msg_type == "pdf":
                        url = f"https://api.ultramsg.com/{instance_id}/messages/document"
                        api_payload = {
                            'token': token,
                            'to': payload_dict.get('to'),
                            'filename': payload_dict.get('filename'),
                            'document': payload_dict.get('document'),
                            'caption': payload_dict.get('caption')
                        }
                    else:
                        url = f"https://api.ultramsg.com/{instance_id}/messages/chat"
                        api_payload = {
                            'token': token,
                            'to': payload_dict.get('to'),
                            'body': payload_dict.get('body')
                        }

                    response = requests.post(url, data=api_payload, timeout=15)
                    
                    if response.status_code in [200, 201]:
                        res_json = response.json()
                        if str(res_json.get("sent", "")).lower() != "false" and not res_json.get("error"):
                            item.status = "sent"
                            item.message_id = str(res_json.get("id", ""))
                            item.updated_at = datetime.now()
                        else:
                            # API returned success HTTP code but logically failed
                            item.retries += 1
                            item.updated_at = datetime.now()
                            if item.retries >= 3:
                                item.status = "failed"
                                item.payload = "{}"  # CLEAR LARGE PAYLOAD
                    else:
                        item.retries += 1
                        item.updated_at = datetime.now()
                        if item.retries >= 3:
                            item.status = "failed"
                            item.payload = "{}"  # CLEAR LARGE PAYLOAD
                            
                except Exception as e:
                    print(f"❌ Error processing queue item {item.id}: {e}")
                    item.retries += 1
                    item.updated_at = datetime.now()
                    if item.retries >= 3:
                        item.status = "failed"
                        item.payload = "{}"  # CLEAR LARGE PAYLOAD

            if pending_items:
                session.commit()

    except Exception as e:
        print(f"❌ WhatsApp queue worker error: {e}")
        traceback.print_exc()

async def notifier_loop():
    while True:
        try:
            # Sleep 15 mins (900 seconds)
            await asyncio.sleep(900)
            # Run the sync function in a thread to not block event loop
            await asyncio.to_thread(check_and_notify)
        except asyncio.CancelledError:
            break
        except Exception as e:
            print(f"Notifier loop error: {e}")

async def whatsapp_queue_loop():
    while True:
        try:
            await asyncio.to_thread(process_whatsapp_queue)
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            break
        except Exception as e:
            print(f"Queue loop error: {e}")
            await asyncio.sleep(10)
