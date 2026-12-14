"""Shared status transitions for admin handles and channel relations."""

from __future__ import annotations

from django.db import transaction

from channels.models import AdminHandle, ChannelAdmin


def refresh_admin_status(admin: AdminHandle) -> AdminHandle:
    """Keep the admin-level status consistent with its channel relations."""
    statuses = list(
        ChannelAdmin.objects.filter(admin=admin).values_list("status", flat=True)
    )
    if statuses and all(
        status == ChannelAdmin.Status.REJECTED for status in statuses
    ):
        new_status = AdminHandle.Status.REJECTED
    elif ChannelAdmin.Status.CONFIRMED in statuses:
        new_status = AdminHandle.Status.CONFIRMED
    else:
        new_status = AdminHandle.Status.SUSPECTED
    if admin.status != new_status:
        admin.status = new_status
        admin.save(update_fields=["status"])
    return admin


@transaction.atomic
def set_admin_status(admin: AdminHandle, status: str) -> AdminHandle:
    """Confirm or reject every relation of an admin at once."""
    if status not in {
        AdminHandle.Status.CONFIRMED,
        AdminHandle.Status.REJECTED,
        AdminHandle.Status.SUSPECTED,
    }:
        raise ValueError("invalid status")
    admin.status = status
    admin.save(update_fields=["status"])
    ChannelAdmin.objects.filter(admin=admin).update(status=status)
    return admin


@transaction.atomic
def set_channel_admin_status(
    relation: ChannelAdmin, status: str
) -> tuple[ChannelAdmin, AdminHandle]:
    """Confirm/reject one channel relation and refresh the admin status."""
    if status not in {
        ChannelAdmin.Status.CONFIRMED,
        ChannelAdmin.Status.REJECTED,
        ChannelAdmin.Status.SUSPECTED,
    }:
        raise ValueError("invalid status")
    relation.status = status
    relation.save(update_fields=["status"])
    admin = relation.admin
    refresh_admin_status(admin)
    return relation, admin
