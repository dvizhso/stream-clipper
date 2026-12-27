"""Статистика работы системы на основе реальных данных базы."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Clip, Moment, Publication, Stream, Streamer
from app.models.stream import StreamStatus

PENDING_REVIEW_STATUSES: tuple[str, ...] = (
    StreamStatus.READY_FOR_REVIEW.value,
    StreamStatus.AWAITING_APPROVAL.value,
)

# Статусы, в которых нарезка уже прошла одобрение (включая сохранённые и опубликованные)
APPROVED_STATUSES: tuple[str, ...] = (
    StreamStatus.APPROVED.value,
    StreamStatus.READY_TO_PUBLISH.value,
    StreamStatus.PUBLISHING.value,
    StreamStatus.PUBLISHED.value,
    StreamStatus.PUBLISHING_FAILED.value,
    StreamStatus.SAVED_WITHOUT_PUBLISHING.value,
)


@dataclass(frozen=True)
class StatsSummary:
    """Сводка показателей. Все значения вычисляются по базе, без выдуманных данных."""

    streamers_total: int
    streams_total: int
    moments_total: int
    clips_total: int
    clips_processed: int
    clips_pending_review: int
    clips_approved: int
    clips_rejected: int
    publications_published: int
    publications_failed: int
    avg_processing_seconds: float | None


def _count(session: Session, model: type, *conditions) -> int:
    stmt = select(func.count()).select_from(model)
    if conditions:
        stmt = stmt.where(*conditions)
    return int(session.scalar(stmt) or 0)


def _average_processing_seconds(session: Session) -> float | None:
    rows = session.execute(
        select(Clip.processing_started_at, Clip.processing_finished_at).where(
            Clip.processing_started_at.is_not(None),
            Clip.processing_finished_at.is_not(None),
        )
    ).all()
    durations = [
        (finished - started).total_seconds()
        for started, finished in rows
        if started is not None and finished is not None and finished >= started
    ]
    if not durations:
        return None
    return round(sum(durations) / len(durations), 1)


def get_stats(session: Session) -> StatsSummary:
    """Собирает статистику по текущему содержимому базы."""
    return StatsSummary(
        streamers_total=_count(session, Streamer),
        streams_total=_count(session, Stream),
        moments_total=_count(session, Moment),
        clips_total=_count(session, Clip),
        clips_processed=_count(
            session,
            Clip,
            (Clip.processing_finished_at.is_not(None)) | (Clip.file_path.is_not(None)),
        ),
        clips_pending_review=_count(session, Clip, Clip.status.in_(PENDING_REVIEW_STATUSES)),
        clips_approved=_count(session, Clip, Clip.status.in_(APPROVED_STATUSES)),
        clips_rejected=_count(
            session, Clip, Clip.status == StreamStatus.REJECTED.value
        ),
        publications_published=_count(session, Publication, Publication.status == "published"),
        publications_failed=_count(session, Publication, Publication.status == "failed"),
        avg_processing_seconds=_average_processing_seconds(session),
    )
