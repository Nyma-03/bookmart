from django.contrib import messages
from django.contrib.auth import logout
from django.shortcuts import redirect


class CompanyMiddleware:
    """Puts the signed-in person's company on request.company, and turns away blocked companies."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.company = None
        user = request.user
        if user.is_authenticated and not user.is_superuser:
            profile = getattr(user, "profile", None)
            company = profile.company if profile else None
            if company is None:
                logout(request)
                messages.error(request, "Your login isn't attached to a company. Contact support.")
                return redirect("login")
            if not company.is_active:
                reason = f" Reason: {company.blocked_reason}" if company.blocked_reason else ""
                logout(request)
                messages.error(request, f"{company.name}'s account is suspended.{reason} Please contact support.")
                return redirect("login")
            request.company = company
        return self.get_response(request)
