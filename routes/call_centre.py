# routes/call_centre.py
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel
from sqlmodel import Session, select
from sqlalchemy.orm import selectinload
from typing import List, Optional
import json
import traceback
from datetime import datetime

from database import get_session
from models import Patient, PatientVisit, Order, Result, TestRange, LabInfo, PrintTemplate, Inventory, TestDefinition, TestParameter, TestResultType
# ✅ Shared templates (with AutoUserTemplates) + helpers
from routes.helpers import templates, get_current_user, log_audit_action, log_activity_action, require_permission, age_to_days
from fastapi.responses import RedirectResponse, JSONResponse
from routes.whatsapp_utils import generate_report_pdf, send_whatsapp_pdf

# --- Google Gemini AI Setup ---
import os
import google.generativeai as genai
_gemini_key = os.environ.get("GEMINI_API_KEY")
if _gemini_key:
    genai.configure(api_key=_gemini_key)

class AIRequest(BaseModel):
    prompt: str

class WhatsAppPayload(BaseModel):
    order_ids: Optional[List[int]] = None

# =============================================================
# ⚡ IN-MEMORY TRACKER for background WhatsApp tasks
# =============================================================
# Keyed by visit_id → { "status": "pending"|"sent"|"failed", "message": str }
_whatsapp_tasks: dict = {}

router = APIRouter(tags=["Call Centre"])

@router.get("/call-centre", response_class=HTMLResponse)
def call_centre_list(
    request: Request, 
    start_date: Optional[str] = None, 
    end_date: Optional[str] = None,
    name: Optional[str] = None,
    patient_id: Optional[str] = None,
    test: Optional[str] = None,
    status_filter: Optional[str] = "All", # Added toggle filter
    session: Session = Depends(get_session)
):
    if not require_permission(request, session, "call_centre"):
        return RedirectResponse(url="/dashboard?error=Permission Denied", status_code=303)
    # Pagination
    try:
        page = max(1, int(request.query_params.get("page", 1)))
    except (ValueError, TypeError):
        page = 1
    
    PAGE_SIZE = 50
    
    # 1. Default dates to TODAY if not provided
    today_str = datetime.now().strftime('%Y-%m-%d')
    if not start_date:
        start_date = today_str
    if not end_date:
        end_date = today_str

    # Ensure Order.result is loaded to check authorization levels
    query = select(PatientVisit).options(
        selectinload(PatientVisit.patient), 
        selectinload(PatientVisit.orders).selectinload(Order.test),
        selectinload(PatientVisit.orders).selectinload(Order.result)
    )
    
    # Date Filtering (Appending 23:59:59 ensures the entire end_date is included)
    query = query.where(PatientVisit.visit_date >= start_date)
    query = query.where(PatientVisit.visit_date <= f"{end_date} 23:59:59")
    
    if patient_id:
        query = query.where(PatientVisit.visit_id.like(f"%{patient_id}%"))
    if name:
        query = query.join(Patient).where(Patient.full_name.like(f"%{name}%"))
        
    visits = session.exec(query.order_by(PatientVisit.visit_date.desc())).all()
    
    patient_data = []
    for v in visits:
        test_list = [o.test.test_name for o in v.orders if o.test]
        if test and test.lower() not in " ".join(test_list).lower():
            continue
            
        total_tests = len(v.orders)
        
        # 2. Strict Status Logic
        has_pending = False
        all_double_auth = True
        
        if total_tests == 0:
            has_pending = True
            all_double_auth = False
        else:
            for o in v.orders:
                res = o.result
                if not res or not res.authorized:
                    has_pending = True
                    all_double_auth = False
                    break
                else:
                    # Safely check for double auth status (handles different possible column names)
                    is_da = getattr(res, 'double_authorized', getattr(res, 'is_double_authorized', False))
                    if not is_da:
                        all_double_auth = False
        
        if has_pending:
            status_text = "Pending"
            status_color = "amber"
        elif all_double_auth:
            status_text = "Double Auth"
            status_color = "emerald"
        else:
            status_text = "Authorize" # Authorized, but not double authorized yet
            status_color = "blue"

        # 3. Apply Toggle Filters
        if status_filter == "Pending":
            # Show if ANY test is pending OR it's only single 'Authorize' (Not Double Auth)
            if status_text == "Double Auth":
                continue
        elif status_filter == "Not Done":
            # Show ONLY if all are Double Auth, but the patient hasn't been called yet
            if status_text != "Double Auth" or v.is_called:
                continue
        elif status_filter == "Call done":
            # Show ONLY if the call is completed
            if not v.is_called:
                continue

        patient_data.append({
            "registration_date": v.visit_date,
            "patient": v.patient,
            "visit": v,
            "tests_names": ", ".join(test_list[:3]) + ("..." if len(test_list) > 3 else ""),
            "status": status_text,
            "status_color": status_color,
            "is_called": v.is_called,
            "is_printed": v.is_printed
        })
    
    # Paginate the results
    total_count = len(patient_data)
    total_pages = max(1, (total_count + PAGE_SIZE - 1) // PAGE_SIZE)
    page = min(page, total_pages)
    offset = (page - 1) * PAGE_SIZE
    patient_data_page = patient_data[offset:offset + PAGE_SIZE]
    
    return templates.TemplateResponse("call_centre.html", {
        "request": request,
        "patient_data": patient_data_page,
        "filters": {
            "start_date": start_date,
            "end_date": end_date,
            "name": name or "",
            "patient_id": patient_id or "",
            "test": test or "",
            "status_filter": status_filter
        },
        "page": page,
        "total_pages": total_pages,
        "total_count": total_count,
    })

@router.get("/view-call-centre/{visit_id}", response_class=HTMLResponse)
def view_call_centre_patient(visit_id: str, request: Request, session: Session = Depends(get_session)):
    if not require_permission(request, session, "call_centre"):
        return RedirectResponse(url="/call-centre?error=Permission Denied", status_code=303)
    visit = session.exec(
        select(PatientVisit)
        .options(
            selectinload(PatientVisit.patient),
            selectinload(PatientVisit.orders).selectinload(Order.test),
            selectinload(PatientVisit.orders).selectinload(Order.result).selectinload(Result.details)
        )
        .where(PatientVisit.visit_id == visit_id)
    ).first()
    
    if not visit:
        raise HTTPException(status_code=404, detail="Visit not found")
        
    patient = visit.patient
    visit_user_name = "System"
    if visit and visit.created_by:
        from models import User
        user = session.get(User, visit.created_by)
        if user:
            visit_user_name = user.full_name or user.username
            
    # Fetch visits with double-authorized results for the "Previous Results" bar
    all_visits = session.exec(
        select(PatientVisit)
        .join(Order, Order.visit_id == PatientVisit.id)
        .where(
            PatientVisit.patient_id == patient.id,
            Order.status == "double_authorized",
        )
        .distinct()
        .order_by(PatientVisit.visit_date.asc())
    ).all()
            
    return templates.TemplateResponse("call_centre_view.html", {
        "request": request,
        "patient": patient,
        "visit": visit,
        "visit_user_name": visit_user_name,
        "all_visits": all_visits
    })

def _deduct_inventory_if_first_action(visit: PatientVisit, session: Session):
    if not visit.is_printed and not visit.is_called:
        # Automatic deduction of tests from inventory
        for order in visit.orders:
            if order.test_id and order.status != "no_sample":
                # Find available tests in inventory ordered by nearest expiration_date
                inventory_items = session.exec(
                    select(Inventory).where(
                        Inventory.material_type == "Test",
                        Inventory.test_id == order.test_id,
                        Inventory.quantity > 0
                    ).order_by(Inventory.expiration_date.asc())
                ).all()
                
                if inventory_items:
                    # Deduct 1 from the nearest expiring item
                    inventory_items[0].quantity -= 1
                    session.add(inventory_items[0])

# ✅ NEW: Added request dependency to track WHO marked the patient as called
@router.post("/api/mark-called/{visit_id}")
def mark_called(visit_id: str, request: Request, session: Session = Depends(get_session)):
    if not require_permission(request, session, "call_centre", "mark_called"):
        return JSONResponse({"success": False, "message": "Permission Denied"}, status_code=403)
    current_user = get_current_user(request, session)
    visit = session.exec(select(PatientVisit).options(selectinload(PatientVisit.orders)).where(PatientVisit.visit_id == visit_id)).first()
    if not visit:
        raise HTTPException(status_code=404, detail="Visit not found")
    
    _deduct_inventory_if_first_action(visit, session)

    visit.is_called = True
    session.add(visit)

    # ---------------------------------------------------------
    # ✅ NEW: INJECT AUDIT LOG HERE (Tracking Call Centre mark)
    # ---------------------------------------------------------
    log_audit_action(
        session=session,
        table_name="patientvisit",
        record_id=visit.id,
        action="UPDATE",
        current_user=current_user,
        new_values={"action": "Patient marked as Called"}
    )
    # ---------------------------------------------------------

    session.commit()
    return {"success": True}

@router.post("/api/mark-printed/{visit_id}")
def mark_printed(visit_id: str, request: Request, session: Session = Depends(get_session)):
    if not require_permission(request, session, "call_centre", "mark_printed"):
        return JSONResponse({"success": False, "message": "Permission Denied"}, status_code=403)
    current_user = get_current_user(request, session)
    visit = session.exec(select(PatientVisit).options(selectinload(PatientVisit.orders)).where(PatientVisit.visit_id == visit_id)).first()
    if not visit:
        raise HTTPException(status_code=404, detail="Visit not found")
    
    _deduct_inventory_if_first_action(visit, session)

    if not visit.is_printed:
        visit.is_printed = True
        session.add(visit)

    # ---------------------------------------------------------
    # ✅ INJECT AUDIT LOG HERE (Tracking Results Print)
    # ---------------------------------------------------------
    log_audit_action(
        session=session,
        table_name="patientvisit",
        record_id=visit.id,
        action="UPDATE",
        current_user=current_user,
        new_values={"action": "Patient Results Printed"}
    )
    # ---------------------------------------------------------

    session.commit()
    return {"success": True}

# ✅ NEW: Added request dependency to track WHO sent the WhatsApp message
@router.post("/api/send-whatsapp/{visit_id}")
def send_whatsapp_results(visit_id: str, request: Request, background_tasks: BackgroundTasks, payload: Optional[WhatsAppPayload] = None, session: Session = Depends(get_session)):
    if not require_permission(request, session, "call_centre", "send_whatsapp"):
        return JSONResponse({"success": False, "message": "Permission Denied"}, status_code=403)
    current_user = get_current_user(request, session)
    visit = session.exec(select(PatientVisit).where(PatientVisit.visit_id == visit_id)).first()
    if not visit:
        raise HTTPException(status_code=404, detail="Visit not found")
    
    patient = session.get(Patient, visit.patient_id)
    if not patient:
        raise HTTPException(status_code=404, detail="Patient not found")
        
    if visit.remaining_amount > 0:
        return JSONResponse({"success": False, "error": "The patient has remaining money not paid."}, status_code=400)
    
    query = select(Order).options(
        selectinload(Order.test).selectinload(TestDefinition.department),
        selectinload(Order.test).selectinload(TestDefinition.test_parameters).selectinload(TestParameter.parameter),
        selectinload(Order.result).selectinload(Result.details)
    ).where(Order.visit_id == visit.id, Order.status != "no_sample")
    if payload and payload.order_ids:
        query = query.where(Order.id.in_(payload.order_ids))
        
    orders = session.exec(query).all()
    orders = sorted(
        orders,
        key=lambda o: (
            o.test.department_id if (o.test and o.test.department_id is not None) else 999999,
            bool(o.test.print_separately) if o.test else False,
            o.id or 0
        )
    )
    test_ids = [order.test_id for order in orders if order.test_id]
    all_result_types = session.exec(
        select(TestResultType).where(TestResultType.test_id.in_(test_ids), TestResultType.is_active == True)
    ).all()
    result_type_map = {}
    for rt in all_result_types:
        result_type_map[(rt.test_id, rt.parameter_id)] = rt.result_type

    def get_result_type(test_id, param_id=None):
        return result_type_map.get((test_id, param_id), "number")

    structured_results = []
    for order in orders:
        test = order.test
        res = order.result
        if not test: continue
        dept_id = test.department_id
        dept_name = test.department.department_name if test.department else ""
        
        # Fetch ranges for this test/patient (same logic as print report)
        ranges = session.exec(
            select(TestRange).where(TestRange.test_id == test.id, TestRange.is_active == True)
        ).all()
        
        patient_days = age_to_days(patient.age or 0, patient.age_unit or "year")
        
        def find_range(param_id=None):
            best = None
            for r in ranges:
                if r.parameter_id == param_id:
                    gender_ok = r.gender_type == "both" or r.gender_type == patient.gender
                    range_from_days = age_to_days(r.age_from, r.age_from_unit or "year")
                    range_to_days = age_to_days(r.age_to, r.age_to_unit or "year")
                    age_ok = range_from_days <= patient_days <= range_to_days
                    if gender_ok and age_ok:
                        best = r
                        break
            if not best and ranges:
                for r in ranges:
                    if r.parameter_id == param_id:
                        return r
            return best
        
        if test.test_parameters:
            structured_results.append({
                "type": "parent",
                "test_name": test.test_name,
                "department_id": dept_id,
                "department_name": dept_name,
                "print_separately": test.print_separately,
                "note": res.note if res else ""
            })
            for tp in test.test_parameters:
                p = tp.parameter
                d = next((dt for dt in res.details if dt.parameter_id == p.id), None) if res else None
                rng = find_range(p.id)
                structured_results.append({
                    "type": "child", "parameter_name": p.parameter_name, "result_value": d.result_value if d else "-",
                    "department_id": dept_id,
                    "department_name": dept_name,
                    "result_type": get_result_type(test.id, p.id),
                    "unit": rng.unit if rng else "",
                    "range": rng.text_range if rng and rng.range_type == "text" else (f"{rng.normal_from} - {rng.normal_to}" if rng and rng.normal_from is not None else ""),
                    "flag": d.flag if d else "",
                    "remark": d.remark if d else ""
                })
        else:
            rng = find_range(None)
            structured_results.append({
                "type": "standalone", "test_name": test.test_name, "result_value": res.result_value if res else "-",
                "department_id": dept_id,
                "department_name": dept_name,
                "result_type": get_result_type(test.id, None),
                "unit": rng.unit if rng else "",
                "range": rng.text_range if rng and rng.range_type == "text" else (f"{rng.normal_from} - {rng.normal_to}" if rng and rng.normal_from is not None else ""),
                "flag": res.flag if res else "",
                "note": res.note if res else "",
                "print_separately": test.print_separately
            })

    lab_info = session.exec(select(LabInfo).limit(1)).first() or LabInfo(lab_name="NexLab")
    template_obj = session.exec(select(PrintTemplate).where(PrintTemplate.template_name == "result_report")).first()
    
    template_data = {
        "elements": [],
        "paperSize": "A4"
    }
    if template_obj:
        try:
            elements = template_obj.elements
            if isinstance(elements, str):
                elements = json.loads(elements)
            if isinstance(elements, dict):
                template_data = elements
            else:
                template_data["elements"] = elements
        except Exception:
            pass

    from routes.helpers import generate_barcode_base64
    barcode_data = generate_barcode_base64(patient.patient_id)
    if "base64," in barcode_data:
        barcode_data = barcode_data.split("base64,")[1]

    try:
        to_phone = patient.phone_number
        if not to_phone:
            raise HTTPException(status_code=400, detail="Patient phone number not found")
        
        to_phone = to_phone.strip().replace(" ", "")
        country_code = getattr(lab_info, 'phone_country_code', '964') or '964'
        if not to_phone.startswith('+'):
            to_phone = "+" + (to_phone if to_phone.startswith(country_code) else country_code + to_phone.lstrip('0'))

        safe_name = "".join(c for c in patient.full_name if c.isalnum() or c in (' ', '_', '-')).strip()
        filename = f"{safe_name}.pdf"
        caption = f"{patient.full_name}"

        # Serialize required data for background
        patient_data = jsonable_encoder(patient)
        visit_data = jsonable_encoder(visit)
        lab_info_data = jsonable_encoder(lab_info)
        user_id = current_user.id if current_user else None
        patient_id_val = patient.id
        visit_id_val = visit.id
        # Optional base_url if generate_report_pdf needs it in Raya
        # req_base_url = str(request.base_url) 
        
        # Mark this visit as "pending" in the in-memory tracker
        _whatsapp_tasks[visit_id] = {"status": "pending", "message": "Generating PDF and sending..."}

        async def process_and_send():
            try:
                from database import engine
                from sqlmodel import Session as BgSession
                
                # generate_report_pdf is async (wraps sync Playwright in asyncio.to_thread internally)
                pdf_bytes = await generate_report_pdf(
                    patient_data, 
                    visit_data, 
                    structured_results, 
                    lab_info_data, 
                    template_data,
                    barcode_data
                )
                
                _whatsapp_tasks[visit_id] = {"status": "pending", "message": "PDF ready, sending via WhatsApp..."}
                
                # send_whatsapp_pdf is synchronous (queue insert) — offload to thread
                import asyncio
                report = await asyncio.to_thread(
                    send_whatsapp_pdf,
                    to_phone, pdf_bytes, filename, caption, lab_info_data, visit_id=visit_id_val
                )
                
                if report.get('status') == 'queued':
                    # ✅ Successfully queued
                    with BgSession(engine) as bg_session:
                        from models import PatientVisit
                        bg_visit = bg_session.exec(select(PatientVisit).where(PatientVisit.id == visit_id_val)).first()
                        if bg_visit:
                            bg_visit.is_whatsapp_sent = True
                            bg_visit.is_called = True
                            bg_session.add(bg_visit)

                            from models import User
                            bg_user = bg_session.get(User, user_id) if user_id else None

                            log_audit_action(
                                session=bg_session,
                                table_name="patientvisit",
                                record_id=bg_visit.id,
                                action="DISPATCH",
                                current_user=bg_user,
                                new_values={"action": "Results sent to patient via WhatsApp and marked as Called", "phone": to_phone}
                            )

                            log_activity_action(
                                bg_session, 
                                "SEND_WHATSAPP", 
                                f"Sent results via WhatsApp to {to_phone} for patient {patient_data.get('full_name', '')}", 
                                bg_user, 
                                "patient", 
                                patient_id_val
                            )
                            bg_session.commit()
                    
                    _whatsapp_tasks[visit_id] = {"status": "sent", "message": "WhatsApp message sent successfully."}
                else:
                    # ❌ UltraMsg did NOT confirm
                    error_msg = report.get("message", "") or report.get("error", "") or "not send"
                    _whatsapp_tasks[visit_id] = {"status": "failed", "message": error_msg}
                    
            except Exception as e:
                import traceback
                traceback.print_exc()
                _whatsapp_tasks[visit_id] = {"status": "failed", "message": str(e)}

        # Fire background task and return immediately
        background_tasks.add_task(process_and_send)
        
        return {"success": True, "message": "Sending in progress...", "poll": True}
            
    except Exception as e:
        traceback.print_exc()
        _whatsapp_tasks[visit_id] = {"status": "failed", "message": str(e)}
        raise HTTPException(status_code=500, detail=f"Error: {str(e)}")


# ============================================================
# ⚡ POLLING ENDPOINT — frontend checks this every 2 seconds
# ============================================================
@router.get("/api/whatsapp-status/{visit_id}")
def whatsapp_send_status(visit_id: str, request: Request, session: Session = Depends(get_session)):
    task = _whatsapp_tasks.get(visit_id)
    if not task:
        return {"status": "unknown", "message": "No active WhatsApp task for this visit."}
    
    response = {"status": task["status"], "message": task["message"]}
    
    # Clean up completed tasks from memory
    if task["status"] in ("sent", "failed"):
        _whatsapp_tasks.pop(visit_id, None)
    
    return response


# ==========================================
# 🤖 FREE AI ANALYSIS ROUTE
# ==========================================
@router.post("/api/ai-analyse")
def ai_analyse_results(req: AIRequest):
    if not _gemini_key:
        return {"success": False, "error": "AI service not configured. Set GEMINI_API_KEY environment variable."}
    try:
        model = genai.GenerativeModel('gemini-2.5-flash')
        response = model.generate_content(req.prompt)
        return {"success": True, "analysis": response.text}
    except Exception as e:
        print(f"AI Error: {e}")
        return {"success": False, "error": str(e)}