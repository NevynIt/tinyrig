"""Admission decisions using native allowance percentages and reset times."""

import math

from .config import BudgetPolicy

MAX_OBSERVATION_AGE = 300


def measured(value):
    return type(value) in (float, int) and math.isfinite(value)


def snapshot(limits: dict, now: float) -> dict:
    by_id = limits.get("rateLimitsByLimitId") or {}
    bucket = by_id.get("codex") or limits.get("rateLimits") or {}
    windows = []
    for field in ("primary", "secondary"):
        window = bucket.get(field) or {}
        duration, reset, used = (window.get(key) for key in ("windowDurationMins", "resetsAt", "usedPercent"))
        if all(measured(value) for value in (duration, reset, used)) and duration > 0 and 0 <= used <= 100:
            windows.append({"duration_minutes": duration, "resets_at": reset, "used_percent": used})
    credits = limits.get("rateLimitResetCredits")
    return {
        "observed_at": now,
        "windows": sorted(windows, key=lambda window: window["duration_minutes"], reverse=True),
        "ordinary_usage_allowed": limits.get("ordinaryUsageAllowed"),
        "reset_credits": credits,
    }


def budget_status(policy: BudgetPolicy, observation: dict, now: float, *,
                  paused: bool, target: float, override: bool) -> dict:
    current = now - observation.get("observed_at", float("-inf")) <= MAX_OBSERVATION_AGE
    windows = [window for window in observation.get("windows", ()) if window["resets_at"] > now] if current else []
    status = {
        "enabled": policy.enabled, "paused": paused, "override": override,
        "target_remaining_percent": target, "observed_at": observation.get("observed_at"),
        "minimum_remaining_percent": policy.minimum_remaining,
        "telemetry": "available" if windows else "unknown", "windows": windows,
        "reset_credits": observation.get("reset_credits") if current else None,
        "max_concurrent": policy.max_concurrent,
    }
    hard_limit = observation.get("ordinary_usage_allowed") is False and current
    if not windows:
        status |= {"discretionary": False, "reason": "allowance telemetry unavailable"}
    else:
        longest = windows[0]
        duration = longest["duration_minutes"] * 60
        seconds_left = longest["resets_at"] - now
        elapsed = max(0, duration - seconds_left)
        ideal = (100 - target) * elapsed / duration
        remaining = 100 - longest["used_percent"]
        within_pace = longest["used_percent"] <= ideal + policy.tolerance and remaining > target
        short_headroom = all(window["used_percent"] < 97 for window in windows[1:])
        status |= {
            "ideal_used_percent": round(ideal, 2),
            "catch_up_percent": round(max(0, ideal - longest["used_percent"]), 2),
            "remaining_percent": round(remaining, 2),
            "available_percent_per_hour": round(max(0, remaining - target) / seconds_left * 3600, 2),
            "discretionary": within_pace and short_headroom,
            "reason": (
                "near a shorter account limit" if not short_headroom else
                "within pacing envelope" if within_pace else "ahead of pacing or at reserve"
            ),
        }
    if (override or not policy.enabled) and not paused:
        status |= {"discretionary": True, "reason": "operator override" if override else "pacing disabled"}
    if paused:
        status |= {"discretionary": False, "reason": "paused by operator"}
    if hard_limit or any(window["used_percent"] >= 100 for window in windows):
        status |= {"discretionary": False, "reason": "provider account limit", "hard_limit": True}
    else:
        status["hard_limit"] = False
    status["admission_stopped"] = status["hard_limit"]
    if policy.minimum_remaining and not status["hard_limit"]:
        if not windows:
            status |= {"admission_stopped": True, "discretionary": False, "reason": "allowance floor requires fresh telemetry"}
        elif any(100 - window["used_percent"] <= policy.minimum_remaining for window in windows):
            status |= {"admission_stopped": True, "discretionary": False, "reason": "minimum remaining allowance reached"}
    return status


def occupancy(token_usage: dict) -> tuple[int, int] | None:
    last = token_usage.get("last") or {}
    used, window = last.get("totalTokens"), token_usage.get("modelContextWindow")
    if type(used) is int and type(window) is int and used >= 0 and window > 0:
        return used, window
    return None
