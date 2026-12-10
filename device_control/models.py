"""Floor plan storage (the Controls floor plan, issue #22)."""

from django.db import models


class PlanCounter(models.Model):
    """The app-wide plan revision counter (one row). It only goes up: every
    draft save, publish, restore, discard and remove takes the next number,
    so a revision a wall screen saw is never valid again once it changed."""

    value = models.BigIntegerField(default=0)


class Plan(models.Model):
    """The draft and the published plan, one row each (``state``)."""

    DRAFT = "draft"
    PUBLISHED = "published"

    state = models.CharField(max_length=10, unique=True,
                             choices=[(DRAFT, "Draft"), (PUBLISHED, "Published")])
    doc = models.JSONField()
    schema_version = models.PositiveSmallIntegerField(default=1)
    revision = models.BigIntegerField()
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.CharField(max_length=150, blank=True)


class PlanRevision(models.Model):
    """A published version, kept so it can be loaded back into the draft.
    Only the newest 20 are kept."""

    revision = models.BigIntegerField(unique=True)
    doc = models.JSONField()
    schema_version = models.PositiveSmallIntegerField(default=1)
    published_at = models.DateTimeField()
    published_by = models.CharField(max_length=150, blank=True)

    class Meta:
        ordering = ("-revision",)


class PlanMedia(models.Model):
    """A tracing photo, re-encoded, at ``/data/plan_media/<id>.<ext>``."""

    id = models.UUIDField(primary_key=True)
    content_type = models.CharField(max_length=20)
    size = models.PositiveIntegerField()
    width = models.PositiveIntegerField()
    height = models.PositiveIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)
