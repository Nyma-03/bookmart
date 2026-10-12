from django.conf import settings
from django.db import models


class Thread(models.Model):
    """One conversation per employee/buyer with the owner."""
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="chat_thread")
    resolved = models.BooleanField(default=False)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at"]

    def __str__(self):
        return f"Chat with {self.user.get_full_name() or self.user.username}"


class Message(models.Model):
    thread = models.ForeignKey(Thread, on_delete=models.CASCADE, related_name="messages")
    sender = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    from_owner = models.BooleanField(default=False)
    body = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)
    is_read = models.BooleanField(default=False)  # read by the other side

    class Meta:
        ordering = ["id"]


def unread_count_for(user, company):
    from accounts.models import Profile, get_role
    if get_role(user) == Profile.ADMIN:
        return Message.objects.filter(from_owner=False, is_read=False, thread__user__profile__company=company).count()
    return Message.objects.filter(thread__user=user, from_owner=True, is_read=False).count()
