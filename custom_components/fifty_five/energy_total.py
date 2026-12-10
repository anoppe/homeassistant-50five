"""Lifetime energy total built from finished charging sessions."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

# Remember counted sessions well beyond the 30-day history window, so a session can
# never be counted twice while it can still show up in the history.
SESSION_RETENTION = timedelta(days=45)


def _energy(value: Any) -> float | None:
    """Return a session's energy in kWh, or None when it is not a usable number."""
    if value is None or isinstance(value, bool):
        return None
    try:
        energy = float(str(value).strip().replace(",", ".")) if isinstance(value, str) else float(value)
    except (TypeError, ValueError):
        return None
    return energy if energy >= 0 else None


class LifetimeEnergyTotal:
    """Running total of the energy of every charging session, counted once.

    The total only goes up: each session adds its energy the first time it is seen,
    and only increases of an already counted session are added later. Sessions that
    drop out of the history, or a history that fails to load, never lower it.
    """

    def __init__(self, stored: dict[str, Any] | None = None) -> None:
        """Restore the total and the counted sessions from storage."""
        stored = stored or {}
        total = _energy(stored.get("total"))
        self.total: float | None = total if "total" in stored else None
        self._sessions: dict[str, dict[str, Any]] = {
            str(session_id): session
            for session_id, session in (stored.get("sessions") or {}).items()
            if isinstance(session, dict)
        }
        if self.total is None:
            # Without a usable total, count every session in the history again.
            self._sessions = {}

    def add_sessions(self, history: list[dict[str, Any]], now: datetime) -> bool:
        """Count new sessions and energy increases; return True when anything changed."""
        changed = self.total is None
        total = self.total or 0.0
        for item in history:
            session_id = item.get("id")
            energy = _energy(item.get("totalEnergy"))
            if session_id is None or energy is None:
                continue
            session = self._sessions.setdefault(
                str(session_id), {"energy": 0.0, "seen": now.isoformat()}
            )
            counted = _energy(session.get("energy")) or 0.0
            if energy > counted:
                total += energy - counted
                session["energy"] = energy
                changed = True

        cutoff = now - SESSION_RETENTION
        for session_id, session in list(self._sessions.items()):
            try:
                seen = datetime.fromisoformat(session.get("seen", ""))
            except (TypeError, ValueError):
                seen = now
            if seen < cutoff:
                del self._sessions[session_id]
                changed = True

        self.total = round(total, 3)
        return changed

    def as_dict(self) -> dict[str, Any]:
        """Return the data to store."""
        return {"total": self.total, "sessions": self._sessions}
