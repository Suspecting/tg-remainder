"""Dashboard KPI counters, urgent renewal queue, and revenue snapshots."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from sqlalchemy import asc, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.db.models import Customer, Payment, Plan, Subscription
from app.domain.enums import SubscriptionStatus
from app.services.export_service import resolve_plan_group_label
from app.services.payment_service import list_payments, monthly_revenue_minor, revenue_last_n_months
from app.services.plan_service import list_plans


@dataclass(frozen=True, slots=True)
class DashboardStats:
    total_customers: int
    active_count: int
    expiring_soon_count: int
    due_today_count: int
    expired_count: int
    paused_count: int
    cancelled_count: int
    monthly_revenue_minor: int
    currency: str


async def get_dashboard_stats(
    session: AsyncSession,
    *,
    today: date,
    tz_name: str = "Asia/Kolkata",
    expiring_window_days: int = 3,
    currency: str = "INR",
) -> DashboardStats:
    total_customers = int(
        await session.scalar(
            select(func.count(Customer.id)).where(Customer.is_archived.is_(False))
        )
        or 0
    )
    window_end = today + timedelta(days=expiring_window_days)

    active_count = int(
        await session.scalar(
            select(func.count(Subscription.id)).where(
                Subscription.status == SubscriptionStatus.ACTIVE,
                Subscription.expiry_date > window_end,
            )
        )
        or 0
    )
    expiring_soon_count = int(
        await session.scalar(
            select(func.count(Subscription.id)).where(
                Subscription.status == SubscriptionStatus.ACTIVE,
                Subscription.expiry_date > today,
                Subscription.expiry_date <= window_end,
            )
        )
        or 0
    )
    due_today_count = int(
        await session.scalar(
            select(func.count(Subscription.id)).where(
                Subscription.status == SubscriptionStatus.ACTIVE,
                Subscription.expiry_date == today,
            )
        )
        or 0
    )
    expired_count = int(
        await session.scalar(
            select(func.count(Subscription.id)).where(
                Subscription.status == SubscriptionStatus.ACTIVE,
                Subscription.expiry_date < today,
            )
        )
        or 0
    )
    paused_count = int(
        await session.scalar(
            select(func.count(Subscription.id)).where(
                Subscription.status == SubscriptionStatus.PAUSED
            )
        )
        or 0
    )
    cancelled_count = int(
        await session.scalar(
            select(func.count(Subscription.id)).where(
                Subscription.status == SubscriptionStatus.CANCELLED
            )
        )
        or 0
    )
    month_rev = await monthly_revenue_minor(
        session, year=today.year, month=today.month, tz_name=tz_name
    )

    return DashboardStats(
        total_customers=total_customers,
        active_count=active_count,
        expiring_soon_count=expiring_soon_count,
        due_today_count=due_today_count,
        expired_count=expired_count,
        paused_count=paused_count,
        cancelled_count=cancelled_count,
        monthly_revenue_minor=month_rev,
        currency=currency,
    )


async def get_dashboard_context(
    session: AsyncSession,
    *,
    today: date,
    tz_name: str = "Asia/Kolkata",
    expiring_window_days: int = 3,
    currency: str = "INR",
) -> dict[str, object]:
    stats = await get_dashboard_stats(
        session,
        today=today,
        tz_name=tz_name,
        expiring_window_days=expiring_window_days,
        currency=currency,
    )
    window_end = today + timedelta(days=expiring_window_days)
    urgent_subs = list(
        (
            await session.scalars(
                select(Subscription)
                .options(selectinload(Subscription.customer), selectinload(Subscription.plan))
                .where(
                    Subscription.status == SubscriptionStatus.ACTIVE,
                    Subscription.expiry_date <= window_end,
                )
                .order_by(asc(Subscription.expiry_date), asc(Subscription.id))
                .limit(25)
            )
        ).all()
    )
    recent_payments: list[Payment] = await list_payments(session, limit=10)
    revenue_series = await revenue_last_n_months(session, today=today, months=6, tz_name=tz_name)
    max_rev = max((int(item["amount_minor"]) for item in revenue_series), default=0)

    # Group all subscriptions by plan in sort_order for collapsible dashboard sections.
    all_plans: list[Plan] = await list_plans(session, active_only=True)
    all_subs = list(
        (
            await session.scalars(
                select(Subscription)
                .options(selectinload(Subscription.customer), selectinload(Subscription.plan))
                .order_by(asc(Subscription.expiry_date), asc(Subscription.id))
            )
        ).all()
    )
    grouped_map: dict[int | None, list[Subscription]] = {}
    for s in all_subs:
        grouped_map.setdefault(s.plan_id, []).append(s)

    plan_groups: list[dict[str, object]] = []
    for p in all_plans:
        p_subs = grouped_map.pop(p.id, [])
        urgent_c = sum(
            1
            for s in p_subs
            if s.status == SubscriptionStatus.ACTIVE and s.expiry_date <= window_end
        )
        plan_groups.append(
            {
                "plan_id": p.id,
                "label": resolve_plan_group_label(p.name),
                "total_count": len(p_subs),
                "urgent_count": urgent_c,
                "subs": p_subs,
            }
        )
    # Include any custom or archived-plan subscriptions so nothing is hidden.
    leftover: list[Subscription] = []
    for rem_list in grouped_map.values():
        leftover.extend(rem_list)
    if leftover:
        leftover.sort(key=lambda s: (s.expiry_date, s.id))
        urgent_c = sum(
            1
            for s in leftover
            if s.status == SubscriptionStatus.ACTIVE and s.expiry_date <= window_end
        )
        plan_groups.append(
            {
                "plan_id": None,
                "label": "CUSTOM BOTS",
                "total_count": len(leftover),
                "urgent_count": urgent_c,
                "subs": leftover,
            }
        )

    return {
        "stats": stats,
        "urgent_subs": urgent_subs,
        "recent_payments": recent_payments,
        "revenue_series": revenue_series,
        "max_revenue_minor": max_rev or 1,
        "plan_groups": plan_groups,
    }
