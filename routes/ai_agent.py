# routes/ai_agent.py
# API endpoints for the Iraqi Arabic AI Lab Setup Agent (Propose -> Confirm / Cancel).

import json
from datetime import datetime, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlmodel import Session, select

from database import get_session
from models import AIActionPlan
from routes.helpers import get_current_user, log_activity_action
from app.services.ai_setup_agent import (
    propose_ai_plan,
    execute_confirmed_plan,
    save_gemini_api_key_to_env,
)

router = APIRouter(tags=["AI Lab Setup Agent"])


class ProposeRequest(BaseModel):
    message: str
    previous_interaction_id: Optional[str] = None


class UpdateApiKeyRequest(BaseModel):
    api_key: str


@router.get("/api/ai-agent/pending")
def get_pending_ai_plan(
    request: Request,
    session: Session = Depends(get_session),
):
    current_user = get_current_user(request, session)
    if not current_user:
        return JSONResponse(status_code=status.HTTP_401_UNAUTHORIZED, content={"success": False, "error": "Unauthorized"})

    cutoff = datetime.now() - timedelta(hours=4)
    pending = session.exec(
        select(AIActionPlan)
        .where(
            AIActionPlan.user_id == current_user.id,
            AIActionPlan.status == "pending",
            AIActionPlan.created_at >= cutoff,
        )
        .order_by(AIActionPlan.id.desc())
    ).first()

    if not pending:
        return {"success": True, "has_pending": False}

    try:
        preview_cards = json.loads(pending.preview_json or "[]")
    except Exception:
        preview_cards = []

    return {
        "success": True,
        "has_pending": True,
        "plan_id": pending.id,
        "user_prompt": pending.user_prompt,
        "assistant_message": pending.assistant_message,
        "interaction_id": pending.interaction_id,
        "preview_cards": preview_cards,
    }


@router.post("/api/ai-agent/propose")
def ai_agent_propose(
    payload: ProposeRequest,
    request: Request,
    session: Session = Depends(get_session),
):
    current_user = get_current_user(request, session)
    if not current_user:
        return JSONResponse(
            status_code=status.HTTP_401_UNAUTHORIZED,
            content={"success": False, "error": "يرجى تسجيل الدخول أولاً."},
        )

    msg = (payload.message or "").strip()
    if not msg:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={"success": False, "error": "يرجى كتابة طلبك أولاً."},
        )

    result = propose_ai_plan(
        request=request,
        session=session,
        current_user=current_user,
        user_message=msg,
        previous_interaction_id=payload.previous_interaction_id,
    )
    return result


@router.post("/api/ai-agent/confirm/{plan_id}")
def ai_agent_confirm(
    plan_id: int,
    request: Request,
    session: Session = Depends(get_session),
):
    current_user = get_current_user(request, session)
    if not current_user:
        return JSONResponse(
            status_code=status.HTTP_401_UNAUTHORIZED,
            content={"success": False, "error": "يرجى تسجيل الدخول أولاً."},
        )

    plan = session.get(AIActionPlan, plan_id)
    if not plan or plan.user_id != current_user.id:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={"success": False, "error": "المقترح غير موجود أو لا يخص حسابك."},
        )

    if plan.status != "pending":
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={"success": False, "error": f"تم التعامل مع هذا المقترح مسبقاً ({plan.status})."},
        )

    result = execute_confirmed_plan(
        request=request,
        session=session,
        plan=plan,
        current_user=current_user,
    )
    return result


@router.post("/api/ai-agent/cancel/{plan_id}")
def ai_agent_cancel(
    plan_id: int,
    request: Request,
    session: Session = Depends(get_session),
):
    current_user = get_current_user(request, session)
    if not current_user:
        return JSONResponse(
            status_code=status.HTTP_401_UNAUTHORIZED,
            content={"success": False, "error": "يرجى تسجيل الدخول أولاً."},
        )

    plan = session.get(AIActionPlan, plan_id)
    if not plan or plan.user_id != current_user.id:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={"success": False, "error": "المقترح غير موجود."},
        )

    if plan.status == "pending":
        plan.status = "cancelled"
        plan.resolved_at = datetime.now()
        session.add(plan)
        session.commit()

    return {"success": True}


@router.post("/api/ai-agent/api-key")
def ai_agent_update_api_key(
    payload: UpdateApiKeyRequest,
    request: Request,
    session: Session = Depends(get_session),
):
    current_user = get_current_user(request, session)
    if not current_user or not (current_user.role == "admin" or current_user.username == "admin"):
        return JSONResponse(
            status_code=status.HTTP_403_FORBIDDEN,
            content={"success": False, "error": "تحديث مفتاح الذكاء الاصطناعي متاح لمدير النظام (Admin) فقط."},
        )

    key = (payload.api_key or "").strip()
    if len(key) < 20:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={"success": False, "error": "المفتاح المُدخل يبدو قصيراً أو غير صالح."},
        )

    save_gemini_api_key_to_env(key)
    log_activity_action(
        session,
        "AI_KEY_UPDATED",
        "Updated GEMINI_API_KEY configuration via AI Agent widget",
        current_user,
    )
    session.commit()
    return {"success": True, "message": "تم حفظ مفتاح Gemini API بنجاح! يمكنك إرسال طلبك الآن."}
