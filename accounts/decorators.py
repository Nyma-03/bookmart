from functools import wraps

from django.contrib import messages
from django.contrib.auth.views import redirect_to_login
from django.shortcuts import redirect

from .models import Profile, get_role


def role_required(*allowed):
    """Allow only the given roles. Wrong role -> sent back to their own home page."""
    def decorator(view):
        @wraps(view)
        def wrapper(request, *args, **kwargs):
            if not request.user.is_authenticated:
                return redirect_to_login(request.get_full_path())
            role = get_role(request.user)
            if role not in allowed:
                messages.error(request, "You don't have access to that page.")
                home = {Profile.BUYER: "portal_home", Profile.PLATFORM: "platform_home"}.get(role, "dashboard")
                return redirect(home)
            return view(request, *args, **kwargs)
        return wrapper
    return decorator


admin_only = role_required(Profile.ADMIN)
staff_required = role_required(Profile.ADMIN, Profile.EMPLOYEE)
buyer_only = role_required(Profile.BUYER)
platform_only = role_required(Profile.PLATFORM)
any_role = role_required(Profile.ADMIN, Profile.EMPLOYEE, Profile.BUYER)
