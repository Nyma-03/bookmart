from django.contrib import messages
from django.contrib.auth import get_user_model
from django.db.models import Count, Q
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.decorators import any_role, admin_only
from accounts.models import Profile, get_role
from bookmart.lines import js

from .models import Message, Thread

User = get_user_model()


def _thread_or_404(request, pk):
    thread = get_object_or_404(Thread.objects.select_related("user"), pk=pk)
    if thread.user.profile.company_id != request.company.id:
        raise Http404  # another company's chat
    if get_role(request.user) != Profile.ADMIN and thread.user_id != request.user.id:
        raise Http404
    return thread


def _mark_read(thread, viewer_is_owner):
    thread.messages.filter(from_owner=not viewer_is_owner, is_read=False).update(is_read=True)


def _serialize(m, viewer_is_owner):
    return {"id": m.id, "body": m.body, "mine": m.from_owner == viewer_is_owner,
            "who": "You" if m.from_owner == viewer_is_owner else (m.sender.get_full_name() or m.sender.username
                                                                  if not m.from_owner else "Owner"),
            "time": timezone.localtime(m.created_at).strftime("%d %b, %I:%M %p")}


@any_role
def chat_home(request):
    is_owner = get_role(request.user) == Profile.ADMIN
    threads, active = [], None
    if is_owner:
        threads = list(Thread.objects.filter(user__profile__company=request.company).select_related("user").annotate(
            unread=Count("messages", filter=Q(messages__from_owner=False, messages__is_read=False))))
        pick = request.GET.get("t")
        active = next((t for t in threads if str(t.pk) == pick), threads[0] if threads else None)
        without = (User.objects.filter(profile__company=request.company, is_active=True, is_superuser=False)
                   .exclude(chat_thread__isnull=False).exclude(profile__role=Profile.ADMIN))
    else:
        active, _ = Thread.objects.get_or_create(user=request.user)
        without = []
    if active:
        _mark_read(active, is_owner)
    return render(request, "chat/chat.html", {
        "threads": threads, "active": active, "is_owner": is_owner, "without": without,
        "first_json": js([_serialize(m, is_owner) for m in active.messages.select_related("sender")]) if active else "[]",
    })


@any_role
def chat_poll(request, pk):
    thread = _thread_or_404(request, pk)
    is_owner = get_role(request.user) == Profile.ADMIN
    after = int(request.GET.get("after") or 0)
    msgs = list(thread.messages.filter(id__gt=after).select_related("sender"))
    _mark_read(thread, is_owner)
    return JsonResponse({"messages": [_serialize(m, is_owner) for m in msgs], "resolved": thread.resolved})


@any_role
@require_POST
def chat_send(request, pk):
    thread = _thread_or_404(request, pk)
    is_owner = get_role(request.user) == Profile.ADMIN
    body = (request.POST.get("body") or "").strip()[:2000]
    if not body:
        return JsonResponse({"error": "Message is empty."}, status=400)
    m = Message.objects.create(thread=thread, sender=request.user, from_owner=is_owner, body=body)
    if thread.resolved and not is_owner:
        thread.resolved = False
    thread.save()
    return JsonResponse({"message": _serialize(m, is_owner)})


@admin_only
@require_POST
def chat_resolve(request, pk):
    thread = _thread_or_404(request, pk)
    thread.resolved = not thread.resolved
    thread.save()
    messages.success(request, "Marked as solved." if thread.resolved else "Re-opened.")
    return redirect(f"/chat/?t={pk}")


@admin_only
@require_POST
def chat_start(request):
    user = get_object_or_404(User, pk=request.POST.get("user") or 0, profile__company=request.company)
    thread, _ = Thread.objects.get_or_create(user=user)
    return redirect(f"/chat/?t={thread.pk}")
