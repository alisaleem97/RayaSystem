from fastapi import APIRouter, Depends, Request, Form, HTTPException, status
from fastapi.responses import HTMLResponse, JSONResponse
from sqlmodel import Session, select
from typing import List, Optional
from datetime import datetime

from app.database import get_session
from app.models import DiscountRule, User
from app.middleware import get_current_user
from routes.helpers import templates

router = APIRouter(tags=["Discount Rules"])

def require_admin(request: Request, session: Session = Depends(get_session)):
    current_user = get_current_user(request, session)
    if not current_user or current_user.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only administrators can access this page.",
        )
    return current_user

@router.get("/discount-rules", response_class=HTMLResponse)
def discount_rules_page(
    request: Request,
    session: Session = Depends(get_session)
):
    current_user = require_admin(request, session)
    return templates.TemplateResponse(
        "discount_rules.html",
        {"request": request, "current_user": current_user}
    )

@router.get("/api/discount-rules", response_class=JSONResponse)
def get_discount_rules(
    request: Request,
    session: Session = Depends(get_session)
):
    # Any logged in user can read the rules for validation on the frontend
    current_user = get_current_user(request, session)
    if not current_user:
        raise HTTPException(status_code=401, detail="Unauthorized")
    rules = session.exec(select(DiscountRule).order_by(DiscountRule.min_total)).all()
    return [
        {
            "id": r.id,
            "min_total": r.min_total,
            "max_total": r.max_total,
            "max_discount": r.max_discount
        } for r in rules
    ]

@router.post("/api/discount-rules")
def create_discount_rule(
    request: Request,
    min_total: float = Form(...),
    max_total: float = Form(...),
    max_discount: float = Form(...),
    session: Session = Depends(get_session)
):
    current_user = require_admin(request, session)
    rule = DiscountRule(
        min_total=min_total,
        max_total=max_total,
        max_discount=max_discount,
        created_by=current_user.id
    )
    session.add(rule)
    session.commit()
    session.refresh(rule)
    return {"message": "Rule created successfully"}

@router.put("/api/discount-rules/{rule_id}")
def update_discount_rule(
    request: Request,
    rule_id: int,
    min_total: float = Form(...),
    max_total: float = Form(...),
    max_discount: float = Form(...),
    session: Session = Depends(get_session)
):
    current_user = require_admin(request, session)
    rule = session.get(DiscountRule, rule_id)
    if not rule:
        raise HTTPException(status_code=404, detail="Rule not found")
    
    rule.min_total = min_total
    rule.max_total = max_total
    rule.max_discount = max_discount
    rule.edited_by = current_user.id
    rule.edited_at = datetime.now()
    
    session.add(rule)
    session.commit()
    return {"message": "Rule updated successfully"}

@router.post("/api/discount-rules/{rule_id}/delete")
def delete_discount_rule(
    request: Request,
    rule_id: int,
    session: Session = Depends(get_session)
):
    current_user = require_admin(request, session)
    rule = session.get(DiscountRule, rule_id)
    if not rule:
        raise HTTPException(status_code=404, detail="Rule not found")
    
    session.delete(rule)
    session.commit()
    return {"message": "Rule deleted successfully"}
