from django.conf import settings

from .models import Profile, get_role


def roles(request):
    user = request.user
    role = get_role(user)
    company = getattr(request, "company", None)
    item = company.item_singular if company else "Product"
    items = company.item_plural if company else "Products"
    ctx = {
        "role": role,
        "is_platform": role == Profile.PLATFORM,
        "is_admin": role == Profile.ADMIN,
        "is_employee": role == Profile.EMPLOYEE,
        "is_buyer": role == Profile.BUYER,
        "is_staff_role": role in (Profile.ADMIN, Profile.EMPLOYEE),
        "PLATFORM_NAME": settings.PLATFORM_NAME,
        "company": company,
        "ITEM": item, "ITEMS": items, "item": item.lower(), "items": items.lower(),
        "DETAIL": company.detail_label if company else "Details",
        "chat_unread": 0,
    }
    if company:
        from chat.models import unread_count_for
        ctx["chat_unread"] = unread_count_for(user, company)
    return ctx
