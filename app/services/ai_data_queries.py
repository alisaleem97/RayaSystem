# app/services/ai_data_queries.py
# Comprehensive Iraqi Arabic System Data Query & Analytics Engine for NexLab (Raya System).
# Answers natural-language questions across all 14 system modules (Patients, Visits, Results,
# Finance/Income, Debts, Tests, Ranges, Packages, Devices, Departments, Sample Types,
# Parameters, Inventory/Expiry, Supplies, Expenses, HR Employees, Users/Audit, Lab Info & Discount Rules).

from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import func
from sqlalchemy.orm import selectinload
from sqlmodel import Session, select

from app.models import (
    ActivityLog,
    AuditLog,
    CalControl,
    Department,
    Device,
    DiscountRule,
    Employee,
    Expense,
    ExpenseType,
    Formula,
    Inventory,
    LabInfo,
    Order,
    Package,
    PackageTest,
    Parameter,
    Partner,
    Patient,
    PatientVisit,
    Payment,
    Province,
    Region,
    ReportNote,
    Result,
    ResultDetail,
    SampleType,
    Supply,
    TestDefinition,
    TestDevice,
    TestParameter,
    TestRange,
    TestResultType,
    User,
)


def fmt_iqd(val: Optional[float]) -> str:
    if val is None:
        return "0 د.ع"
    v = float(val)
    if v.is_integer():
        return f"{int(v):,} د.ع"
    return f"{v:,.2f} د.ع"


# ===================================================================
# 1. ARABIC / ENGLISH DEPARTMENT & SAMPLE TYPE SYNONYM MAPS
# ===================================================================

DEPT_SYNONYMS: Dict[str, List[str]] = {
    "hematology": ["امراض الدم", "أمراض الدم", "الدم", "دم", "هيماتولوجي", "hematology", "haematology"],
    "chemsitry": ["الكيمياء", "كيمياء", "بايوكيمستري", "كيمستري", "chemistry", "chemsitry", "biochemistry", "clinical chemistry"],
    "hormones": ["الهرمونات", "هرمونات", "هورمونات", "هرمون", "hormones", "hormone", "endocrinology"],
    "immunology": ["المناعة", "مناعة", "اميونولوجي", "immunology", "immune"],
    "tumar marker": ["الاورام", "الأورام", "دلالات الاورام", "دلالات الأورام", "اورام", "أورام", "tumor", "tumar", "tumor marker", "tumar marker"],
    "virology": ["الفيروسات", "فيروسات", "فايروسات", "فايروس", "virology", "virus"],
    "serology": ["السيرولوجي", "سيرولوجي", "المصول", "مصول", "serology"],
    "microbiology": ["الاحياء المجهرية", "الأحياء المجهرية", "مايكروبايولوجي", "ميكروبيولوجي", "بكتيريا", "microbiology", "micro"],
    "genetic": ["الوراثة", "وراثة", "الجينات", "جينات", "genetic", "genetics"],
    "histopathology": ["الانسجة", "الأنسجة", "انسجة", "أنسجة", "نسيج", "histopathology", "pathology"],
    "culture": ["الزرع", "زرع", "مزرعة", "مزارع", "culture", "cultures"],
}

SAMPLE_SYNONYMS: Dict[str, List[str]] = {
    "serum c": ["سيرم", "سيروم", "مصل", "مصل الدم", "serum", "serum c"],
    "serum h": ["سيرم هرمون", "serum h"],
    "whole blood edta": ["دم كامل", "دم ايديتا", "ايديتا", "edta", "whole blood", "whole blood edta", "دم"],
    "plasma edta": ["بلازما", "بلازما ايديتا", "plasma", "plasma edta"],
    "plasma na citrate": ["سترات", "صوديوم سترات", "citrate", "na citrate", "plasma na citrate"],
    "urine": ["ادرار", "إدرار", "بول", "عينة ادرار", "عينة بول", "urine"],
    "urine 24hrs": ["ادرار 24 ساعة", "بول 24 ساعة", "urine 24hrs", "24h urine"],
    "stool": ["خروج", "براز", "غائط", "عينة خروج", "stool"],
    "semen": ["سائل منوي", "مني", "نطف", "semen"],
    "csf": ["سائل النخاع", "نخاع شوكي", "csf"],
    "sputum": ["قشع", "بلغم", "بصاق", "sputum"],
    "esr": ["ترسيب", "esr"],
}


def resolve_department(session: Session, query: str) -> Optional[Department]:
    q = (query or "").strip().lower()
    if not q:
        return None
    for pfx in ("قسم ", "بقسم ", "للقسم ", "في قسم ", "ال"):
        if q.startswith(pfx) and len(q) > len(pfx) + 1:
            q = q[len(pfx):].strip()

    depts = session.exec(select(Department)).all()
    # Direct match
    for d in depts:
        dn = (d.department_name or "").strip().lower()
        if q == dn or q in dn or dn in q:
            return d

    # Synonym match
    for canonical, syns in DEPT_SYNONYMS.items():
        if any(q == s or s in q or q in s for s in syns):
            for d in depts:
                if canonical in (d.department_name or "").strip().lower():
                    return d
    return None


def resolve_sample_type(session: Session, query: str) -> Optional[SampleType]:
    q = (query or "").strip().lower()
    if not q:
        return None
    for pfx in ("عينة ", "نوع العينة ", "نوع عينة ", "بعينة ", "ال"):
        if q.startswith(pfx) and len(q) > len(pfx) + 1:
            q = q[len(pfx):].strip()

    samples = session.exec(select(SampleType)).all()
    for s in samples:
        sn = (s.sample_name or "").strip().lower()
        if q == sn:
            return s

    for canonical, syns in SAMPLE_SYNONYMS.items():
        if any(q == syn or syn in q for syn in syns):
            for s in samples:
                if canonical == (s.sample_name or "").strip().lower():
                    return s
            for s in samples:
                if canonical in (s.sample_name or "").strip().lower():
                    return s

    for s in samples:
        sn = (s.sample_name or "").strip().lower()
        if q in sn or sn in q:
            return s
    return None


# ===================================================================
# 2. DATE & PERIOD PARSER
# ===================================================================

def parse_arabic_date_period(text: str) -> Dict[str, Any]:
    """Parses date/period expressions from Iraqi Arabic / MSA / English queries."""
    now = datetime.now()
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    today_end = now.replace(hour=23, minute=59, second=59, microsecond=999999)
    t = (text or "").lower()

    # Check explicit YYYY-MM-DD dates
    dates = re.findall(r"\b(20\d{2}-\d{2}-\d{2})\b", t)
    if len(dates) >= 2:
        try:
            d1 = datetime.strptime(dates[0], "%Y-%m-%d").replace(hour=0, minute=0, second=0)
            d2 = datetime.strptime(dates[1], "%Y-%m-%d").replace(hour=23, minute=59, second=59)
            return {"mode": "custom", "start": d1, "end": d2, "label_ar": f"من {dates[0]} إلى {dates[1]}"}
        except ValueError:
            pass
    elif len(dates) == 1:
        try:
            d1 = datetime.strptime(dates[0], "%Y-%m-%d").replace(hour=0, minute=0, second=0)
            d2 = d1.replace(hour=23, minute=59, second=59)
            return {"mode": "custom", "start": d1, "end": d2, "label_ar": f"تاريخ {dates[0]}"}
        except ValueError:
            pass

    if re.search(r"\b(?:امس|أمس|البارحة|البارحه|يوم امس|yesterday)\b", t):
        y_start = today_start - timedelta(days=1)
        y_end = today_end - timedelta(days=1)
        return {"mode": "yesterday", "start": y_start, "end": y_end, "label_ar": f"أمس ({y_start.strftime('%Y-%m-%d')})"}

    if re.search(r"\b(?:اسبوع|أسبوع|الاسبوع|الأسبوع|اخر 7 ايام|week)\b", t):
        w_start = today_start - timedelta(days=7)
        return {"mode": "week", "start": w_start, "end": today_end, "label_ar": "آخر 7 أيام"}

    if re.search(r"\b(?:شهر|الشهر|هذا الشهر|الشهر الحالي|شهري|month)\b", t):
        m_start = today_start.replace(day=1)
        return {"mode": "month", "start": m_start, "end": today_end, "label_ar": f"هذا الشهر ({m_start.strftime('%Y-%m')})"}

    if re.search(r"\b(?:سنة|السنة|هذه السنة|سنوي|year)\b", t) and not re.search(r"\d+\s*سنة", t):
        yr_start = today_start.replace(month=1, day=1)
        return {"mode": "year", "start": yr_start, "end": today_end, "label_ar": f"سنة {yr_start.year}"}

    if re.search(r"\b(?:الكلي|الاجمالي|الإجمالي|كل الاوقات|كل الأوقات|العام|كامل|all|total)\b", t):
        return {"mode": "all", "start": None, "end": None, "label_ar": "الإجمالي الكلي (كل الأوقات)"}

    if re.search(r"\b(?:اليوم|هاليوم|اليومي|today)\b", t):
        return {"mode": "today", "start": today_start, "end": today_end, "label_ar": f"اليوم ({today_start.strftime('%Y-%m-%d')})"}

    return {"mode": "auto", "start": today_start, "end": today_end, "label_ar": f"اليوم ({today_start.strftime('%Y-%m-%d')})"}


# ===================================================================
# 3. DOMAIN DATA QUERY FUNCTIONS
# ===================================================================

def _calc_financials_for_range(
    session: Session,
    start_dt: Optional[datetime],
    end_dt: Optional[datetime],
) -> Dict[str, Any]:
    v_stmt = (
        select(PatientVisit)
        .options(selectinload(PatientVisit.patient))
        .join(Patient, PatientVisit.patient_id == Patient.id)
        .where(Patient.is_active == True, PatientVisit.is_active == True)
    )
    e_stmt = select(Expense)
    if start_dt is not None:
        v_stmt = v_stmt.where(PatientVisit.visit_date >= start_dt)
        e_stmt = e_stmt.where(Expense.expense_date >= start_dt)
    if end_dt is not None:
        v_stmt = v_stmt.where(PatientVisit.visit_date <= end_dt)
        e_stmt = e_stmt.where(Expense.expense_date <= end_dt)

    visits = session.exec(v_stmt.order_by(PatientVisit.visit_date.desc())).all()
    expenses = session.exec(e_stmt.order_by(Expense.expense_date.desc())).all()

    total_received = sum((v.received_amount or 0.0) for v in visits)
    total_discount = sum((v.discount_amount or 0.0) for v in visits)
    total_tax = sum((v.tax_amount or 0.0) for v in visits)
    total_remain = sum((v.remaining_amount or 0.0) for v in visits)
    gross_without_discount = total_received + total_remain + total_discount - total_tax
    total_expense = sum((e.amount or 0.0) for e in expenses)
    net_income = total_received - total_expense

    return {
        "visits": visits,
        "expenses": expenses,
        "visits_count": len(visits),
        "expenses_count": len(expenses),
        "gross_without_discount": round(gross_without_discount, 2),
        "total_received": round(total_received, 2),
        "total_discount": round(total_discount, 2),
        "total_tax": round(total_tax, 2),
        "total_remain": round(total_remain, 2),
        "total_expense": round(total_expense, 2),
        "net_income": round(net_income, 2),
    }


def query_financial_report(session: Session, text: str) -> Dict[str, Any]:
    period = parse_arabic_date_period(text)
    fin = _calc_financials_for_range(session, period["start"], period["end"])
    all_fin = None
    if period["mode"] in ("auto", "today") and fin["visits_count"] == 0 and fin["expenses_count"] == 0:
        all_fin = _calc_financials_for_range(session, None, None)

    cards: List[Dict[str, Any]] = [
        {
            "mode": "info",
            "badge_ar": f"التقرير المالي — {period['label_ar']}",
            "title": f"صافي الدخل: {fmt_iqd(fin['net_income'])}",
            "fields": [
                {"label": "عدد الزيارات", "value": f"{fin['visits_count']} زيارة"},
                {"label": "المبلغ الكلي (قبل الخصم)", "value": fmt_iqd(fin["gross_without_discount"])},
                {"label": "المبلغ المستلم (الكاش)", "value": fmt_iqd(fin["total_received"])},
                {"label": "مجموع الخصومات", "value": fmt_iqd(fin["total_discount"])},
                {"label": "المبالغ المتبقية (الديون)", "value": fmt_iqd(fin["total_remain"])},
                {"label": "مجموع المصاريف", "value": f"{fmt_iqd(fin['total_expense'])} ({fin['expenses_count']} صرفية)"},
                {"label": "الصافي (المستلم - المصاريف)", "value": fmt_iqd(fin["net_income"])},
            ],
        }
    ]

    if all_fin and all_fin["visits_count"] > 0:
        cards.append(
            {
                "mode": "info",
                "badge_ar": "الإحصائية المالية الكلية للنظام",
                "title": f"إجمالي المستلم الكلي: {fmt_iqd(all_fin['total_received'])}",
                "fields": [
                    {"label": "إجمالي الزيارات بالنظام", "value": f"{all_fin['visits_count']} زيارة"},
                    {"label": "إجمالي المبالغ قبل الخصم", "value": fmt_iqd(all_fin["gross_without_discount"])},
                    {"label": "إجمالي المقبوضات", "value": fmt_iqd(all_fin["total_received"])},
                    {"label": "إجمالي الخصومات", "value": fmt_iqd(all_fin["total_discount"])},
                    {"label": "إجمالي الديون المتبقية", "value": fmt_iqd(all_fin["total_remain"])},
                    {"label": "إجمالي المصاريف", "value": fmt_iqd(all_fin["total_expense"])},
                    {"label": "الصافي الكلي", "value": fmt_iqd(all_fin["net_income"])},
                ],
            }
        )
        msg = (
            f"بالنسبة لـ **{period['label_ar']}** لا توجد زيارات مسجلة بعد (0 د.ع).\n"
            f"عرضتلك أيضاً **الإحصائية المالية الكلية للنظام** ({all_fin['visits_count']} زيارة بإجمالي مقبوضات {fmt_iqd(all_fin['total_received'])} وصافي {fmt_iqd(all_fin['net_income'])}):"
        )
    else:
        msg = (
            f"تدلل! هذا التقرير المالي المفصل لـ **{period['label_ar']}**:\n"
            f"• عدد الزيارات: **{fin['visits_count']}** | المستلم: **{fmt_iqd(fin['total_received'])}** | المتبقي: **{fmt_iqd(fin['total_remain'])}** | الصافي: **{fmt_iqd(fin['net_income'])}**"
        )

    return {
        "assistant_message_ar": msg,
        "preview_cards": cards,
    }


def query_remaining_debts(session: Session, text: str = "") -> Dict[str, Any]:
    stmt = (
        select(PatientVisit)
        .options(selectinload(PatientVisit.patient), selectinload(PatientVisit.orders))
        .join(Patient, PatientVisit.patient_id == Patient.id)
        .where(
            Patient.is_active == True,
            PatientVisit.is_active == True,
            PatientVisit.remaining_amount > 0,
        )
        .order_by(PatientVisit.visit_date.desc())
    )
    all_debt_visits = [
        v for v in session.exec(stmt).all()
        if round(float(v.remaining_amount or 0.0), 0) > 0
    ]

    users = session.exec(select(User)).all()
    user_dict = {u.id: u.full_name for u in users}

    # Check if user asked about a specific patient's remaining balance
    t_clean = re.sub(
        r"\b(?:منو|من|المراجعين|المرضى|مراجع|مريض|للمريض|للمراجع|اللي|الذي|عليه|عليهم|عدهم|بذمته|بذمتهم|على|عن|حساب|باقي|الباقي|متبقي|المتبقي|ديون|الديون|فلوس|مطلوب|مطلوبين|ما|دافع|مسدد|شكد|كم|تقرير|اليوم|امس|أمس)\b",
        " ",
        text or "",
        flags=re.I,
    ).strip()
    t_clean = re.sub(r"\s+", " ", t_clean).strip(" ؟?!.")

    filtered_visits = all_debt_visits
    if len(t_clean) >= 3:
        cand_Matches = [
            v for v in all_debt_visits
            if v.patient and (
                t_clean.lower() in (v.patient.full_name or "").lower()
                or t_clean.lower() in (v.patient.patient_id or "").lower()
            )
        ]
        if cand_Matches:
            filtered_visits = cand_Matches

    if not filtered_visits:
        return {
            "assistant_message_ar": "الحمد لله! لا يوجد أي مراجع عليه مبلغ متبقي (باقي) غير مسدد في النظام حالياً (الباقي الكلي: 0 د.ع).",
            "preview_cards": [],
        }

    total_debt = sum(round(float(v.remaining_amount or 0.0), 0) for v in filtered_visits)

    # Group by patient so the user sees both a per-patient summary AND per-visit details
    by_patient: Dict[int, Dict[str, Any]] = {}
    for v in filtered_visits:
        pid = v.patient_id
        p_name = v.patient.full_name if v.patient else f"مراجع #{pid}"
        p_code = v.patient.patient_id if v.patient else "—"
        p_phone = f"{v.patient.phone_key or ''}{v.patient.phone_number or ''}" if (v.patient and v.patient.phone_number) else "—"
        rem = round(float(v.remaining_amount or 0.0), 0)
        paid = round(float(v.received_amount or 0.0), 0)
        if pid not in by_patient:
            by_patient[pid] = {
                "patient_name": p_name,
                "patient_code": p_code,
                "phone": p_phone,
                "total_remain": 0.0,
                "total_paid": 0.0,
                "visits_count": 0,
            }
        by_patient[pid]["total_remain"] += rem
        by_patient[pid]["total_paid"] += paid
        by_patient[pid]["visits_count"] += 1

    sorted_patients = sorted(by_patient.values(), key=lambda x: (-x["total_remain"], x["patient_name"]))

    # Build direct, crystal-clear text summary listing the patients and their exact remaining amounts
    lines_ar = [
        f"يوجد **{len(sorted_patients)} مراجعين** (في **{len(filtered_visits)} زيارة**) عليهم مبالغ متبقية (باقي) بإجمالي **{fmt_iqd(total_debt)}**:"
    ]
    for idx, p_info in enumerate(sorted_patients[:12], start=1):
        v_note = f"({p_info['visits_count']} زيارات)" if p_info["visits_count"] > 1 else "(زيارة واحدة)"
        lines_ar.append(
            f"{idx}. **{p_info['patient_name']}** — الباقي: **{fmt_iqd(p_info['total_remain'])}** | المدفوع: {fmt_iqd(p_info['total_paid'])} {v_note}"
        )

    patient_summary_fields = [
        {"label": "عدد المراجعين المطلوبين", "value": f"{len(sorted_patients)} مراجع ({len(filtered_visits)} زيارة)"},
        {"label": "إجمالي المبالغ المتبقية (الباقي الكلي)", "value": fmt_iqd(total_debt)},
    ]
    for p_info in sorted_patients[:15]:
        phone_tag = f" | 📞 {p_info['phone']}" if p_info["phone"] != "—" else ""
        patient_summary_fields.append({
            "label": f"👤 {p_info['patient_name']} ({p_info['patient_code']})",
            "value": f"الباقي: {fmt_iqd(p_info['total_remain'])} | المدفوع: {fmt_iqd(p_info['total_paid'])} | الزيارات: {p_info['visits_count']}{phone_tag}",
        })

    visit_detail_fields = []
    for v in filtered_visits[:15]:
        p_name = v.patient.full_name if v.patient else f"#{v.patient_id}"
        rem = round(float(v.remaining_amount or 0.0), 0)
        paid = round(float(v.received_amount or 0.0), 0)
        disc = round(float(v.discount_amount or 0.0), 0)
        visit_total = sum((o.final_price or 0.0) for o in v.orders) if v.orders else (paid + rem)
        dt_str = v.visit_date.strftime("%Y-%m-%d %H:%M") if v.visit_date else "—"
        creator = user_dict.get(v.created_by, "—")
        disc_tag = f" | خصم: {fmt_iqd(disc)}" if disc > 0 else ""
        visit_detail_fields.append({
            "label": f"{p_name} — تاريخ {dt_str}",
            "value": f"الباقي: {fmt_iqd(rem)} | المدفوع: {fmt_iqd(paid)} من أصل {fmt_iqd(visit_total)}{disc_tag} | الموظف: {creator}",
        })

    return {
        "assistant_message_ar": "\n".join(lines_ar),
        "preview_cards": [
            {
                "mode": "info",
                "badge_ar": "المراجعون الذين عليهم باقي",
                "title": f"إجمالي الباقي: {fmt_iqd(total_debt)}",
                "fields": patient_summary_fields,
            },
            {
                "mode": "info",
                "badge_ar": "تفاصيل الزيارات المتبقية",
                "title": f"{len(filtered_visits)} زيارة غير مسددة بالكامل",
                "fields": visit_detail_fields,
            },
        ],
    }


def query_discount_visits(session: Session) -> Dict[str, Any]:
    stmt = (
        select(PatientVisit)
        .options(selectinload(PatientVisit.patient))
        .join(Patient, PatientVisit.patient_id == Patient.id)
        .where(
            Patient.is_active == True,
            PatientVisit.is_active == True,
            PatientVisit.discount_amount > 0,
        )
        .order_by(PatientVisit.visit_date.desc())
    )
    visits = [v for v in session.exec(stmt).all() if (v.discount_amount or 0) > 0]
    if not visits:
        return {
            "assistant_message_ar": "لا توجد زيارات مسجل عليها خصم في النظام حالياً.",
            "preview_cards": [],
        }
    total_disc = sum((v.discount_amount or 0.0) for v in visits)
    fields = [
        {"label": "عدد الزيارات المشمولة بخصم", "value": f"{len(visits)} زيارة"},
        {"label": "إجمالي الخصومات الممنوحة", "value": fmt_iqd(total_disc)},
    ]
    lines = [f"يوجد **{len(visits)} زيارة** ممنوح لها خصم بإجمالي **{fmt_iqd(total_disc)}**:"]
    for idx, v in enumerate(visits[:12], start=1):
        p_name = v.patient.full_name if v.patient else f"#{v.patient_id}"
        dt_str = v.visit_date.strftime("%Y-%m-%d") if v.visit_date else "—"
        note_str = f" ({v.discount_note})" if v.discount_note else ""
        lines.append(f"{idx}. **{p_name}** — خصم: **{fmt_iqd(v.discount_amount)}** | التاريخ: {dt_str}{note_str}")
        fields.append({
            "label": f"{p_name} ({dt_str})",
            "value": f"خصم: {fmt_iqd(v.discount_amount)} | المدفوع: {fmt_iqd(v.received_amount)}{note_str}",
        })
    return {
        "assistant_message_ar": "\n".join(lines),
        "preview_cards": [
            {
                "mode": "info",
                "badge_ar": "تقرير خصومات المراجعين",
                "title": f"إجمالي الخصومات: {fmt_iqd(total_disc)}",
                "fields": fields,
            }
        ],
    }


def query_patient_specific(session: Session, query_term: str) -> Optional[Dict[str, Any]]:
    q = (query_term or "").strip()
    if not q or len(q) < 2:
        return None

    patients = session.exec(
        select(Patient)
        .where(
            Patient.is_active == True,
            (Patient.full_name.ilike(f"%{q}%"))
            | (Patient.patient_id.ilike(f"%{q}%"))
            | (Patient.phone_number.ilike(f"%{q}%")),
        )
        .order_by(Patient.id.desc())
        .limit(5)
    ).all()

    if not patients:
        return None

    cards: List[Dict[str, Any]] = []
    for p in patients:
        visits = session.exec(
            select(PatientVisit)
            .where(PatientVisit.patient_id == p.id, PatientVisit.is_active == True)
            .order_by(PatientVisit.visit_date.desc())
        ).all()
        orders = session.exec(
            select(Order)
            .options(selectinload(Order.test), selectinload(Order.result))
            .where(Order.patient_id == p.id)
            .order_by(Order.id.desc())
        ).all()

        total_paid = sum((v.received_amount or 0.0) for v in visits)
        total_rem = sum((v.remaining_amount or 0.0) for v in visits)

        fields = [
            {"label": "كود المريض", "value": p.patient_id},
            {"label": "العمر / الجنس", "value": f"{p.age or '—'} {p.age_unit or ''} | {p.gender}"},
            {"label": "الهاتف", "value": f"{p.phone_key or ''}{p.phone_number or '—'}"},
            {"label": "الطبيب المعالج", "value": p.doctor or "—"},
            {"label": "عدد الزيارات", "value": f"{len(visits)} زيارة (مدفوع: {fmt_iqd(total_paid)} | متبقي: {fmt_iqd(total_rem)})"},
        ]
        if orders:
            order_lines = []
            for o in orders[:10]:
                t_name = o.test.test_name if o.test else f"Test #{o.test_id}"
                res_val = "قيد الانتظار"
                if o.result:
                    auth_tag = "✓ مصادق" if o.result.authorized else "غير مصادق"
                    res_val = f"{o.result.result_value or 'تفصيلي'} ({auth_tag})"
                order_lines.append(f"{t_name}: {res_val}")
            fields.append({"label": f"الفحوصات ({len(orders)})", "value": " ، ".join(order_lines)})

        cards.append({
            "mode": "info",
            "badge_ar": "بطاقة مريض",
            "title": f"{p.full_name} ({p.patient_id})",
            "fields": fields,
        })

    return {
        "assistant_message_ar": f"تم العثور على **{len(patients)} مريض** مطابق لبحثك «{q}»:",
        "preview_cards": cards,
    }


def query_patients_overview(session: Session, text: str) -> Dict[str, Any]:
    # Check if searching for a specific patient name
    m_search = re.search(
        r"(?:ابحث\s+عن\s+مريض|ابحث\s+عن\s+مراجع|مريض\s+اسمه|مراجع\s+اسمه|معلومات\s+المريض|معلومات\s+المراجع|نتائج\s+المريض|نتائج\s+المراجع|فحوصات\s+المريض|تحاليل\s+المريض)\s+([A-Za-z0-9_\-\u0600-\u06FF\s]{2,40})",
        text,
        re.I,
    )
    if m_search:
        cand = m_search.group(1).strip()
        for stop_w in ("اليوم", "امس", "أمس", "المسجلين", "اللي", "الذي", "كم", "شكد", "عدد", "عليه", "عليهم", "باقي", "متبقي", "خصم"):
            if cand == stop_w or cand.startswith(stop_w + " "):
                cand = ""
                break
        if cand:
            spec = query_patient_specific(session, cand)
            if spec:
                return spec
            return {
                "assistant_message_ar": f"لم أجد مريضاً في النظام باسم أو رقم «{cand}».",
                "preview_cards": [],
            }

    period = parse_arabic_date_period(text)
    total_patients = session.exec(select(func.count()).select_from(Patient).where(Patient.is_active == True)).one()
    total_visits = session.exec(select(func.count()).select_from(PatientVisit).where(PatientVisit.is_active == True)).one()

    v_stmt = (
        select(PatientVisit)
        .options(selectinload(PatientVisit.patient))
        .join(Patient, PatientVisit.patient_id == Patient.id)
        .where(Patient.is_active == True, PatientVisit.is_active == True)
    )
    if period["start"]:
        v_stmt = v_stmt.where(PatientVisit.visit_date >= period["start"])
    if period["end"]:
        v_stmt = v_stmt.where(PatientVisit.visit_date <= period["end"])
    period_visits = session.exec(v_stmt.order_by(PatientVisit.visit_date.desc())).all()

    recent_visits = session.exec(
        select(PatientVisit)
        .options(selectinload(PatientVisit.patient))
        .join(Patient, PatientVisit.patient_id == Patient.id)
        .where(Patient.is_active == True, PatientVisit.is_active == True)
        .order_by(PatientVisit.visit_date.desc())
        .limit(12)
    ).all()

    fields = [
        {"label": f"زيارات {period['label_ar']}", "value": f"{len(period_visits)} زيارة"},
        {"label": "إجمالي المرضى المسجلين بالنظام", "value": f"{total_patients} مريض"},
        {"label": "إجمالي الزيارات الكلي", "value": f"{total_visits} زيارة"},
    ]
    display_list = period_visits[:12] if (period["mode"] != "auto" and period_visits) else recent_visits[:10]
    list_title = f"زيارات {period['label_ar']}" if (period["mode"] != "auto" and period_visits) else "أحدث الزيارات المسجلة بالنظام"

    lines = [
        f"إحصائيات المرضى والزيارات:\n"
        f"• **{period['label_ar']}**: **{len(period_visits)} زيارة**\n"
        f"• **إجمالي المرضى بالنظام**: **{total_patients} مريض** (**{total_visits} زيارة** إجمالية)"
    ]

    for idx, v in enumerate(display_list, start=1):
        p = v.patient
        p_name = p.full_name if p else f"#{v.patient_id}"
        dt_str = v.visit_date.strftime("%Y-%m-%d %H:%M") if v.visit_date else "—"
        status_flags = []
        if v.is_printed:
            status_flags.append("مطبوع")
        if v.is_whatsapp_sent:
            status_flags.append("واتساب ✓")
        if v.remaining_amount and round(float(v.remaining_amount), 0) > 0:
            status_flags.append(f"باقي {fmt_iqd(v.remaining_amount)}")
        flag_str = f" | {' | '.join(status_flags)}" if status_flags else ""
        fields.append({
            "label": f"{idx}. {p_name} ({dt_str})",
            "value": f"المدفوع: {fmt_iqd(v.received_amount)}{flag_str}",
        })

    return {
        "assistant_message_ar": "\n".join(lines),
        "preview_cards": [
            {
                "mode": "info",
                "badge_ar": "سجل المرضى والزيارات",
                "title": list_title,
                "fields": fields,
            }
        ],
    }


def query_orders_and_results_status(session: Session) -> Dict[str, Any]:
    all_orders = session.exec(
        select(Order).options(
            selectinload(Order.test),
            selectinload(Order.patient),
            selectinload(Order.result),
        ).order_by(Order.id.desc())
    ).all()

    total_orders = len(all_orders)
    with_result = [o for o in all_orders if o.result is not None]
    pending_orders = [o for o in all_orders if o.result is None]
    authorized_results = [o for o in with_result if o.result.authorized]
    unauth_results = [o for o in with_result if not o.result.authorized]
    double_auth_results = [o for o in with_result if o.result.double_authorized]

    visits = session.exec(select(PatientVisit).where(PatientVisit.is_active == True)).all()
    unprinted = [v for v in visits if not v.is_printed]
    unsent_wa = [v for v in visits if not v.is_whatsapp_sent]

    fields = [
        {"label": "إجمالي الفحوصات المطلوبة (Orders)", "value": f"{total_orders} فحص"},
        {"label": "فحوصات بانتظار إدخال النتيجة", "value": f"{len(pending_orders)} فحص"},
        {"label": "نتائج مدخلة بانتظار المصادقة", "value": f"{len(unauth_results)} نتيجة"},
        {"label": "نتائج مصادقة (Authorized)", "value": f"{len(authorized_results)} نتيجة"},
        {"label": "نتائج بتوثيق مزدوج (Double Auth)", "value": f"{len(double_auth_results)} نتيجة"},
        {"label": "زيارات غير مطبوعة / لم يرسل لها واتساب", "value": f"غير مطبوعة: {len(unprinted)} | بدون واتساب: {len(unsent_wa)}"},
    ]

    for o in pending_orders[:6]:
        p_name = o.patient.full_name if o.patient else f"Patient #{o.patient_id}"
        t_name = o.test.test_name if o.test else f"Test #{o.test_id}"
        fields.append({
            "label": f"⏳ معلق: {t_name}",
            "value": f"المريض: {p_name} | الطلب: {o.order_number}",
        })

    return {
        "assistant_message_ar": (
            f"ملخص حالة الفحوصات والنتائج في النظام:\n"
            f"• إجمالي الطلبات: **{total_orders}** (منها **{len(pending_orders)}** بانتظار النتيجة، و **{len(unauth_results)}** بانتظار المصادقة، و **{len(authorized_results)}** مصادق عليها)."
        ),
        "preview_cards": [
            {
                "mode": "info",
                "badge_ar": "حالة الفحوصات والنتائج",
                "title": f"مكتمل: {len(with_result)} / {total_orders}",
                "fields": fields,
            }
        ],
    }


def query_test_or_catalog(session: Session, text: str, find_test_fn: Any) -> Dict[str, Any]:
    # 1. Check if asking for tests of a specific department
    m_dept = re.search(r"(?:تحاليل|فحوصات)\s+قسم\s+([A-Za-z0-9_\-\u0600-\u06FF\s]+)", text, re.I)
    if m_dept:
        dept = resolve_department(session, m_dept.group(1).strip())
        if dept:
            d_tests = session.exec(
                select(TestDefinition).where(TestDefinition.department_id == dept.id).order_by(TestDefinition.id.asc())
            ).all()
            fields = [
                {"label": "القسم", "value": f"{dept.department_name} (#{dept.id})"},
                {"label": "عدد التحاليل في القسم", "value": f"{len(d_tests)} تحليل"},
            ]
            for t in d_tests[:20]:
                fields.append({
                    "label": f"{t.test_name} ({t.test_short_name})",
                    "value": fmt_iqd(t.price),
                })
            return {
                "assistant_message_ar": f"يوجد **{len(d_tests)} تحليل** في قسم **{dept.department_name}**:",
                "preview_cards": [
                    {
                        "mode": "info",
                        "badge_ar": f"تحاليل قسم {dept.department_name}",
                        "title": f"{len(d_tests)} تحليل",
                        "fields": fields,
                    }
                ],
            }

    # 2. Check if asking about a specific test
    m_spec = re.search(
        r"(?:سعر\s+تحليل|سعر\s+فحص|شكد\s+سعر|تفاصيل\s+تحليل|معلومات\s+تحليل|رينج\s+تحليل|الرينج\s+الطبيعي\s+لتحليل|نوع\s+نتيجة\s+تحليل|تحليل|فحص)\s+([A-Za-z0-9_\-\u0600-\u06FF\s]{2,35})",
        text,
        re.I,
    )
    if m_spec:
        cand = m_spec.group(1).strip()
        cand = re.sub(r"\b(?:شكد|كم|شنو|ما\s+هو|بكم|سعره|بالنظام)\b", "", cand, flags=re.I).strip()
        if cand and cand not in ("الموجودة", "الكل", "جميع", "قسم"):
            t_obj = find_test_fn(session, cand)
            if t_obj:
                dept = session.get(Department, t_obj.department_id)
                st = session.get(SampleType, t_obj.sample_type_id)
                tds = session.exec(select(TestDevice).where(TestDevice.test_id == t_obj.id)).all()
                devs = [session.get(Device, td.device_id) for td in tds]
                dev_names = [d.device_name for d in devs if d]
                rts = session.exec(select(TestResultType).where(TestResultType.test_id == t_obj.id)).all()
                ranges = session.exec(select(TestRange).where(TestRange.test_id == t_obj.id)).all()

                fields = [
                    {"label": "اسم التحليل", "value": f"{t_obj.test_name} (#{t_obj.id})"},
                    {"label": "المختصر", "value": t_obj.test_short_name or "N/A"},
                    {"label": "السعر", "value": fmt_iqd(t_obj.price)},
                    {"label": "القسم", "value": dept.department_name if dept else "N/A"},
                    {"label": "نوع العينة", "value": st.sample_name if st else "N/A"},
                    {"label": "الأجهزة المرتبطة", "value": "، ".join(dev_names) if dev_names else "غير محدد"},
                    {"label": "نوع النتيجة", "value": "، ".join(f"{r.result_type} ({r.selection_options or ''})" for r in rts) if rts else "رقمي افتراضي"},
                ]
                for idx, rng in enumerate(ranges[:8], start=1):
                    rng_val = rng.text_range if rng.range_type == "text" else f"{rng.normal_from} — {rng.normal_to} {rng.unit or ''}"
                    fields.append({
                        "label": f"رينج #{idx} ({rng.gender_type} | {rng.age_from}-{rng.age_to} {rng.age_from_unit})",
                        "value": rng_val,
                    })
                return {
                    "assistant_message_ar": (
                        f"تفاصيل تحليل **{t_obj.test_name}** ({t_obj.test_short_name}):\n"
                        f"• السعر: **{fmt_iqd(t_obj.price)}** | القسم: **{dept.department_name if dept else 'N/A'}** | العينة: **{st.sample_name if st else 'N/A'}** | عدد الرينجات: **{len(ranges)}**"
                    ),
                    "preview_cards": [
                        {
                            "mode": "info",
                            "badge_ar": "بطاقة تفاصيل تحليل",
                            "title": f"{t_obj.test_name} ({t_obj.test_short_name})",
                            "fields": fields,
                        }
                    ],
                }

    # 3. General Tests Catalog Summary
    all_tests = session.exec(select(TestDefinition).order_by(TestDefinition.id.asc())).all()
    avail_count = sum(1 for t in all_tests if t.is_available)
    prices = [t.price for t in all_tests if t.price and t.price > 0]
    min_p = min(prices) if prices else 0
    max_p = max(prices) if prices else 0
    depts = session.exec(select(Department)).all()

    fields = [
        {"label": "إجمالي التحاليل في النظام", "value": f"{len(all_tests)} تحليل ({avail_count} متاح)"},
        {"label": "نطاق الأسعار", "value": f"من {fmt_iqd(min_p)} إلى {fmt_iqd(max_p)}"},
    ]
    for d in depts:
        cnt = sum(1 for t in all_tests if t.department_id == d.id)
        if cnt > 0:
            fields.append({"label": f"قسم {d.department_name}", "value": f"{cnt} تحليل"})

    return {
        "assistant_message_ar": (
            f"يوجد في النظام **{len(all_tests)} تحليل مختبري** موزعة على **{len(depts)} قسم**.\n"
            "يمكنك سؤالي عن أي تحليل محدد (مثلاً: `تفاصيل تحليل CBC` أو `تحاليل قسم الهرمونات`)."
        ),
        "preview_cards": [
            {
                "mode": "info",
                "badge_ar": "دليل التحاليل والأقسام",
                "title": f"إجمالي التحاليل: {len(all_tests)}",
                "fields": fields,
            }
        ],
    }


def query_packages_info(session: Session) -> Dict[str, Any]:
    pkgs = session.exec(
        select(Package).options(selectinload(Package.package_tests)).order_by(Package.id.asc())
    ).all()
    if not pkgs:
        return {"assistant_message_ar": "لا توجد باكجات مسجلة في النظام حالياً.", "preview_cards": []}

    cards = []
    for p in pkgs:
        tids = [pt.test_id for pt in p.package_tests]
        tests = session.exec(select(TestDefinition).where(TestDefinition.id.in_(tids))).all() if tids else []
        sum_indiv = sum((t.price or 0.0) for t in tests)
        fields = [
            {"label": "اسم الباكج", "value": f"{p.package_name} ({p.package_short_name})"},
            {"label": "سعر الباكج", "value": fmt_iqd(p.price)},
            {"label": "مجموع أسعار التحاليل منفردة", "value": fmt_iqd(sum_indiv)},
            {"label": f"التحاليل المشمولة ({len(tests)})", "value": "، ".join(t.test_name for t in tests) if tests else "لا توجد تحاليل مربوطة"},
        ]
        if p.package_note:
            fields.append({"label": "ملاحظة", "value": p.package_note})
        cards.append({
            "mode": "info",
            "badge_ar": f"باكج #{p.id}",
            "title": f"{p.package_name} — {fmt_iqd(p.price)}",
            "fields": fields,
        })

    return {
        "assistant_message_ar": f"يوجد **{len(pkgs)} باكجات / عروض** في النظام:",
        "preview_cards": cards,
    }


def query_devices_info(session: Session) -> Dict[str, Any]:
    devices = session.exec(select(Device).order_by(Device.id.asc())).all()
    all_tds = session.exec(select(TestDevice)).all()
    counts_by_dev: Dict[int, int] = {}
    for td in all_tds:
        counts_by_dev[td.device_id] = counts_by_dev.get(td.device_id, 0) + 1

    fields = [{"label": "إجمالي الأجهزة المختبرية", "value": f"{len(devices)} جهاز"}]
    for d in devices:
        cnt = counts_by_dev.get(d.id, 0)
        ser = f" | السيريال: {d.serial_number}" if d.serial_number and d.serial_number != "N/A" else ""
        fields.append({
            "label": f"#{d.id} {d.device_name}",
            "value": f"{cnt} تحليل مربوط{ser}",
        })

    return {
        "assistant_message_ar": f"يوجد **{len(devices)} جهاز مختبري** مسجل في النظام:",
        "preview_cards": [
            {
                "mode": "info",
                "badge_ar": "أجهزة المختبر",
                "title": f"إجمالي الأجهزة: {len(devices)}",
                "fields": fields,
            }
        ],
    }


def query_departments_and_samples_info(session: Session) -> Dict[str, Any]:
    depts = session.exec(select(Department).order_by(Department.id.asc())).all()
    samples = session.exec(select(SampleType).order_by(SampleType.id.asc())).all()
    params_count = session.exec(select(func.count()).select_from(Parameter)).one()
    notes = session.exec(select(ReportNote).order_by(ReportNote.id.asc())).all()

    dept_fields = [{"label": f"#{d.id} {d.department_name}", "value": d.department_note or "نشط"} for d in depts]
    sample_fields = [
        {"label": "عدد أنواع العينات", "value": f"{len(samples)} نوع عينة"},
        {"label": "العينات المسجلة", "value": "، ".join(s.sample_name for s in samples[:25]) + ("..." if len(samples) > 25 else "")},
        {"label": "عدد البراميترات (Parameters)", "value": f"{params_count} براميتر"},
        {"label": "عدد ملاحظات التقارير", "value": f"{len(notes)} ملاحظة"},
    ]

    return {
        "assistant_message_ar": (
            f"إعدادات الأقسام والعينات في النظام:\n"
            f"• **{len(depts)} قسم** | **{len(samples)} نوع عينة** | **{params_count} براميتر** | **{len(notes)} ملاحظة تقارير**"
        ),
        "preview_cards": [
            {
                "mode": "info",
                "badge_ar": "الأقسام المختبرية",
                "title": f"{len(depts)} قسم",
                "fields": dept_fields,
            },
            {
                "mode": "info",
                "badge_ar": "العينات والبراميترات",
                "title": f"{len(samples)} نوع عينة",
                "fields": sample_fields,
            },
        ],
    }


def query_inventory_and_supplies(session: Session) -> Dict[str, Any]:
    items = session.exec(
        select(Inventory)
        .options(selectinload(Inventory.test), selectinload(Inventory.supply))
        .where(Inventory.is_active == True)
        .order_by(Inventory.expiration_date.asc())
    ).all()
    supplies = session.exec(select(Supply).where(Supply.is_active == True)).all()
    cal_controls = session.exec(
        select(CalControl).options(selectinload(CalControl.test), selectinload(CalControl.device)).order_by(CalControl.id.desc())
    ).all()

    now = datetime.now()
    soon_cutoff = now + timedelta(days=30)
    expired_count = 0
    soon_count = 0

    inv_fields = [
        {"label": "إجمالي مواد المخزن", "value": f"{len(items)} مادة"},
        {"label": "إجمالي المستلزمات (Supplies)", "value": f"{len(supplies)} مستلزم ({'، '.join(s.name for s in supplies) or '—'})"},
        {"label": "سجلات المعايرة والكونترول", "value": f"{len(cal_controls)} سجل"},
    ]

    for it in items:
        mat_name = (it.test.test_name if it.test else "Test") if it.material_type == "Test" else (it.supply.name if it.supply else "Supply")
        exp_str = it.expiration_date.strftime("%Y-%m-%d") if it.expiration_date else "—"
        status_tag = "صالح"
        if it.expiration_date:
            if it.expiration_date < now:
                status_tag = "⚠️ منتهي الصلاحية!"
                expired_count += 1
            elif it.expiration_date <= soon_cutoff:
                status_tag = "⏰ قريب الانتهاء"
                soon_count += 1
        inv_fields.append({
            "label": f"{mat_name} ({it.material_type})",
            "value": f"الكمية: {it.quantity:g} {it.unit} | اكسباير: {exp_str} ({status_tag})",
        })

    return {
        "assistant_message_ar": (
            f"حالة المخزن والمستلزمات:\n"
            f"• عدد مواد المخزن: **{len(items)}** (منها **{expired_count}** منتهية الصلاحية و **{soon_count}** قريبة الانتهاء خلال 30 يوم)."
        ),
        "preview_cards": [
            {
                "mode": "info",
                "badge_ar": "المخزن والمستلزمات (Inventory)",
                "title": f"{len(items)} مادة في المخزن",
                "fields": inv_fields,
            }
        ],
    }


def query_expenses_info(session: Session, text: str) -> Dict[str, Any]:
    types = session.exec(select(ExpenseType).order_by(ExpenseType.id.asc())).all()
    expenses = session.exec(
        select(Expense).options(selectinload(Expense.expense_type)).order_by(Expense.expense_date.desc())
    ).all()
    total_exp = sum((e.amount or 0.0) for e in expenses)

    fields = [
        {"label": "إجمالي المصاريف المسجلة", "value": f"{fmt_iqd(total_exp)} ({len(expenses)} عملية صرف)"},
        {"label": "أنواع المصاريف المتاحة", "value": "، ".join(t.type_name for t in types) if types else "لا توجد"},
    ]
    for e in expenses[:12]:
        t_name = e.expense_type.type_name if e.expense_type else f"Type #{e.type_id}"
        dt_str = e.expense_date.strftime("%Y-%m-%d") if e.expense_date else "—"
        fields.append({
            "label": f"{t_name} ({dt_str})",
            "value": f"{fmt_iqd(e.amount)}" + (f" — {e.note}" if e.note else ""),
        })

    return {
        "assistant_message_ar": f"إجمالي المصاريف في النظام: **{fmt_iqd(total_exp)}** عبر **{len(expenses)} صرفية** و **{len(types)} نوع مصاريف**:",
        "preview_cards": [
            {
                "mode": "info",
                "badge_ar": "تقرير المصاريف والصرفيات",
                "title": f"الإجمالي: {fmt_iqd(total_exp)}",
                "fields": fields,
            }
        ],
    }


def query_hr_and_users(session: Session) -> Dict[str, Any]:
    employees = session.exec(select(Employee).where(Employee.is_active == True).order_by(Employee.id.asc())).all()
    users = session.exec(select(User).order_by(User.id.asc())).all()
    total_salaries = sum((emp.salary or 0.0) for emp in employees)

    emp_fields = [
        {"label": "عدد الموظفين (HR)", "value": f"{len(employees)} موظف"},
        {"label": "مجموع الرواتب الشهرية", "value": fmt_iqd(total_salaries)},
    ]
    for emp in employees:
        hrs = f"{emp.working_hours_start or '—'} - {emp.working_hours_end or '—'}"
        emp_fields.append({
            "label": f"👤 {emp.full_name}",
            "value": f"الراتب: {fmt_iqd(emp.salary)} | الدوام: {hrs} | 📞 {emp.phone or '—'}",
        })

    user_fields = [
        {"label": "عدد حسابات المستخدمين", "value": f"{len(users)} حساب"},
    ]
    for u in users:
        status_str = "🟢 متصل" if u.is_online else "⚪ غير متصل"
        user_fields.append({
            "label": f"{u.full_name} (@{u.username})",
            "value": f"الصلاحية: {u.role} | {status_str}",
        })

    return {
        "assistant_message_ar": (
            f"بيانات الموارد البشرية وحسابات النظام:\n"
            f"• عدد الموظفين: **{len(employees)}** (إجمالي الرواتب: **{fmt_iqd(total_salaries)}**)\n"
            f"• عدد حسابات المستخدمين: **{len(users)}**"
        ),
        "preview_cards": [
            {
                "mode": "info",
                "badge_ar": "الموارد البشرية (HR)",
                "title": f"{len(employees)} موظف",
                "fields": emp_fields,
            },
            {
                "mode": "info",
                "badge_ar": "مستخدمو النظام",
                "title": f"{len(users)} مستخدم",
                "fields": user_fields,
            },
        ],
    }


def query_lab_info_and_rules(session: Session) -> Dict[str, Any]:
    lab = session.exec(select(LabInfo)).first()
    rules = session.exec(select(DiscountRule).order_by(DiscountRule.min_total.asc())).all()
    provinces = session.exec(select(Province)).all()
    regions = session.exec(select(Region)).all()
    partners = session.exec(select(Partner)).all()

    lab_fields = []
    if lab:
        lab_fields = [
            {"label": "اسم المختبر", "value": lab.lab_name or "غير محدد"},
            {"label": "العنوان الفرعي", "value": lab.lab_title or "—"},
            {"label": "الأطباء", "value": f"{lab.first_doctor_name or '—'} | {lab.second_doctor_name or '—'}"},
            {"label": "الهاتف", "value": f"{lab.lab_phone_1 or '—'} | {lab.lab_phone_2 or '—'}"},
            {"label": "العنوان", "value": lab.lab_address or "—"},
            {"label": "العملة / الضريبة", "value": f"{lab.lab_currency} | الضريبة: {lab.tax_percentage}%"},
            {"label": "المحافظات / المناطق / الشركاء", "value": f"{len(provinces)} محافظة | {len(regions)} منطقة | {len(partners)} شريك"},
        ]
    else:
        lab_fields = [{"label": "معلومات المختبر", "value": "لم يتم إعداد بيانات المختبر بعد"}]

    rule_fields = [{"label": "عدد قواعد الخصم", "value": f"{len(rules)} قاعدة"}]
    for r in rules[:10]:
        rule_fields.append({
            "label": f"من {fmt_iqd(r.min_total)} إلى {fmt_iqd(r.max_total)}",
            "value": f"أقصى خصم مسموح: {fmt_iqd(r.max_discount)}",
        })

    return {
        "assistant_message_ar": (
            f"معلومات المختبر وقواعد الخصم والمناطق:\n"
            f"• المختبر: **{lab.lab_name if lab and lab.lab_name else 'NexLab'}** | قواعد الخصم: **{len(rules)} قاعدة**"
        ),
        "preview_cards": [
            {
                "mode": "info",
                "badge_ar": "معلومات المختبر والجغرافيا",
                "title": lab.lab_name if lab and lab.lab_name else "معلومات المختبر",
                "fields": lab_fields,
            },
            {
                "mode": "info",
                "badge_ar": "قواعد الخصم (Discount Rules)",
                "title": f"{len(rules)} قاعدة خصم",
                "fields": rule_fields,
            },
        ],
    }


def query_system_overview(session: Session) -> Dict[str, Any]:
    now = datetime.now()
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    today_end = now.replace(hour=23, minute=59, second=59, microsecond=999999)

    today_fin = _calc_financials_for_range(session, today_start, today_end)
    all_fin = _calc_financials_for_range(session, None, None)

    total_patients = session.exec(select(func.count()).select_from(Patient).where(Patient.is_active == True)).one()
    total_tests = session.exec(select(func.count()).select_from(TestDefinition)).one()
    total_ranges = session.exec(select(func.count()).select_from(TestRange)).one()
    total_devices = session.exec(select(func.count()).select_from(Device)).one()
    total_depts = session.exec(select(func.count()).select_from(Department)).one()
    total_pkgs = session.exec(select(func.count()).select_from(Package)).one()
    total_orders = session.exec(select(func.count()).select_from(Order)).one()
    total_results = session.exec(select(func.count()).select_from(Result)).one()
    total_inv = session.exec(select(func.count()).select_from(Inventory).where(Inventory.is_active == True)).one()
    total_emp = session.exec(select(func.count()).select_from(Employee).where(Employee.is_active == True)).one()

    cards = [
        {
            "mode": "info",
            "badge_ar": "ملخص المرضى والمالية",
            "title": f"إجمالي المرضى: {total_patients} | الزيارات: {all_fin['visits_count']}",
            "fields": [
                {"label": "زيارات اليوم / دخل اليوم", "value": f"{today_fin['visits_count']} زيارة | {fmt_iqd(today_fin['total_received'])}"},
                {"label": "إجمالي المقبوضات الكلي", "value": fmt_iqd(all_fin["total_received"])},
                {"label": "إجمالي الديون المتبقية", "value": fmt_iqd(all_fin["total_remain"])},
                {"label": "إجمالي المصاريف الكلي", "value": fmt_iqd(all_fin["total_expense"])},
                {"label": "صافي الدخل الكلي", "value": fmt_iqd(all_fin["net_income"])},
                {"label": "الفحوصات المطلوبة / النتائج", "value": f"{total_orders} فحص مطلوب | {total_results} نتيجة مدخلة"},
            ],
        },
        {
            "mode": "info",
            "badge_ar": "ملخص إعدادات المختبر والمخزن",
            "title": f"{total_tests} تحليل | {total_devices} جهاز",
            "fields": [
                {"label": "التحاليل / الرينجات الطبيعية", "value": f"{total_tests} تحليل | {total_ranges} رينج طبيعي"},
                {"label": "الأقسام / الأجهزة / الباكجات", "value": f"{total_depts} قسم | {total_devices} جهاز | {total_pkgs} باكج"},
                {"label": "مواد المخزن / الموظفين", "value": f"{total_inv} مادة بالمخزن | {total_emp} موظف"},
            ],
        },
    ]

    return {
        "assistant_message_ar": (
            "تدلل! هذا **الملخص الشامل لكل بيانات وإحصائيات النظام** حالياً:"
        ),
        "preview_cards": cards,
    }


# ===================================================================
# 4. MASTER ROUTER FOR DATA QUERIES
# ===================================================================

def try_answer_data_query(session: Session, norm_text: str, find_test_fn: Any) -> Optional[Dict[str, Any]]:
    """Detects if the user's message is a question / inquiry about system data
    and returns a structured response with `assistant_message_ar` and `preview_cards`.
    Returns None if the message is an action command (create/update/delete).
    """
    t = (norm_text or "").strip().lower()
    if not t:
        return None

    # Do NOT intercept explicit mutation commands (add / edit / delete / link)
    if re.search(
        r"^\s*(?:ضيف|اضافة|سوي|انشئ|عدل|غير|خلي|بدل|احذف|امسح|شيل|الغي|اربط|نقل|سجل|ادخل|add|create|update|edit|delete|remove)\b",
        t,
        re.I,
    ):
        return None

    # 1. System overview / general stats
    if re.search(r"(?:ملخص\s+النظام|احصائيات\s+النظام|احصائيات\s+المختبر|ملخص\s+المختبر|شكو\s+ماكو\s+بالنظام|تقرير\s+شامل|لوحة\s+التحكم|dashboard|overview|summary)", t):
        return query_system_overview(session)

    # 2. Remaining debts / unpaid balances (supports Iraqi 'باقي', 'متبقي', 'عليه باقي', 'مطلوب', 'بذمته', 'ما مسدد', etc.)
    if re.search(
        r"(?:\bباقي\b|\bالباقي\b|\bمتبقي\b|\bالمتبقي\b|الديون|\bديون\b|\bدين\b|المبالغ\s+المتبقية|عليه\s+فلوس|عليهم\s+فلوس|عليه\s+باقي|عليهم\s+باقي|بذمته|بذمتهم|مطلوبين|مطلوب\s+فلوس|ما\s+دافع|ما\s+مسدد|غير\s+مسدد|remaining|debts)",
        t,
    ):
        return query_remaining_debts(session, norm_text)

    # 2b. Patient Discounts report
    if re.search(
        r"(?:تقرير\s+الخصم|تقرير\s+الخصومات|عنده\s+خصم|عدهم\s+خصم|عندهم\s+خصم|عليه\s+خصم|عليهم\s+خصم|شكد\s+خصمنا|الخصومات\s+الممنوحة)",
        t,
    ):
        return query_discount_visits(session)

    # 3. Financial / Income / Revenue / Net Profit reports
    if re.search(r"(?:دخل|الدخل|وارد|الوارد|ايراد|الإيراد|الايرادات|مبيعات|أرباح|ارباح|صافي|الصافي|التقرير\s+المالي|تقرير\s+الدخل|شكد\s+المقبوض|income|revenue|profit)", t):
        return query_financial_report(session, norm_text)

    # 4. Expenses report
    if re.search(r"(?:مصاريف|المصاريف|صرفيات|الصرفيات|انواع\s+المصاريف|شكد\s+صرفنا|expenses)", t):
        return query_expenses_info(session, norm_text)

    # 5. Inventory / Expiring items / Supplies / CalControl
    if re.search(r"(?:مخزن|المخزن|مواد\s+المخزن|اكسباير|الاكسباير|منتهية\s+الصلاحية|قريبة\s+الانتهاء|مستلزمات|المستلزمات|معايرة|كونترول|inventory|supplies|expiry|expired)", t):
        return query_inventory_and_supplies(session)

    # 6. HR Employees / Salaries / Users
    if re.search(r"(?:موظف|موظفين|الموظفين|رواتب|الرواتب|الموارد\s+البشرية|مستخدمين|المستخدمين|الحسابات|منو\s+متصل|employees|salaries|users|hr)", t):
        return query_hr_and_users(session)

    # 7. Pending Orders / Results / Call Centre / Double Auth
    if re.search(r"(?:تحاليل\s+معلقة|التحاليل\s+المعلقة|غير\s+مكتملة|ما\s+كاملة|بانتظار\s+النتيجة|بانتظار\s+المصادقة|التوثيق\s+المزدوج|غير\s+مطبوعة|ما\s+انطبعت|ما\s+مطبوعة|ما\s+اندزله\s+واتساب|حالة\s+النتائج|حالة\s+الفحوصات|pending\s+orders|results\s+status)", t):
        return query_orders_and_results_status(session)

    # 8. Patients & Visits
    if re.search(r"(?:المرضى|مرضى|المراجعين|مراجعين|زيارات|الزيارات|ابحث\s+عن\s+مريض|معلومات\s+المريض|نتائج\s+المريض|مريض\s+اسمه|كم\s+مريض|شكد\s+عدد\s+المرضى|patients|visits)", t):
        return query_patients_overview(session, norm_text)

    # 9. Packages
    if re.search(r"(?:الباكجات|باكجات|العروض|البروفايلات|تفاصيل\s+باكج|شنو\s+الباكجات|كم\s+باكج|packages)", t):
        return query_packages_info(session)

    # 10. Devices
    if re.search(r"(?:الأجهزة|الاجهزة|اجهزة\s+المختبر|شنو\s+الاجهزة|كم\s+جهاز|قائمة\s+الاجهزة|devices)", t):
        return query_devices_info(session)

    # 11. Departments / Sample Types / Parameters / Report Notes
    if re.search(r"(?:الأقسام|الاقسام|اقسام\s+المختبر|أنواع\s+العينات|انواع\s+العينات|العينات|البراميترات|ملاحظات\s+التقارير|departments|sample\s+types|parameters)", t) and not re.search(r"(?:تحاليل\s+قسم|فحوصات\s+قسم)", t):
        return query_departments_and_samples_info(session)

    # 12. Lab Info / Discount Rules / Geography / Partners
    if re.search(r"(?:معلومات\s+المختبر|اسم\s+المختبر|عنوان\s+المختبر|قواعد\s+الخصم|الخصومات\s+المسموحة|المحافظات|المناطق|الشركاء|lab\s+info|discount\s+rules|partners)", t):
        return query_lab_info_and_rules(session)

    # 13. Tests / Prices / Ranges / Specific Test Question
    if re.search(r"(?:التحاليل|الفحوصات|كم\s+تحليل|شكد\s+سعر|سعر\s+تحليل|سعر\s+فحص|تفاصيل\s+تحليل|معلومات\s+تحليل|رينج\s+تحليل|الرينج\s+الطبيعي|تحاليل\s+قسم|فحوصات\s+قسم|اسعار\s+التحاليل|tests)", t):
        return query_test_or_catalog(session, norm_text, find_test_fn)

    # 14. Check if user simply typed a known test name, patient name, or device name to inquire about it
    t_cand = find_test_fn(session, norm_text)
    if t_cand and len(norm_text) <= 35:
        return query_test_or_catalog(session, f"تفاصيل تحليل {t_cand.test_name}", find_test_fn)

    p_spec = query_patient_specific(session, norm_text)
    if p_spec and len(norm_text) <= 40:
        return p_spec

    return None
