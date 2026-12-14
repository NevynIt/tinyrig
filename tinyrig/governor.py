"""Admission decisions using native allowance percentages and reset times."""

import math

from .config import BudgetPolicy

MAX_OBSERVATION_AGE = 300
HEADROOM_PER_EXTRA_TURN = 2
DIAL_PERCENT_DECIMALS = 1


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


def paced_fraction(elapsed: float, speed: int) -> float:
    if speed == 0:
        return 0
    if speed == 100:
        return 1
    position = speed / 100
    weight = position / (1 - position) * math.exp(6 * (position - .5))
    return elapsed * weight / (1 - elapsed + elapsed * weight)


def budget_status(policy: BudgetPolicy, observation: dict, now: float, *,
                  paused: bool, target: float, override: bool, speed: int | None = None) -> dict:
    current = now - observation.get("observed_at", float("-inf")) <= MAX_OBSERVATION_AGE
    windows = [window for window in observation.get("windows", ()) if window["resets_at"] > now] if current else []
    status = {
        "enabled": policy.enabled, "paused": paused, "override": override,
        "target_remaining_percent": target, "observed_at": observation.get("observed_at"),
        "speed_position": 50 if speed is None else speed,
        "telemetry": "available" if windows else "unknown", "windows": windows,
        "reset_credits": observation.get("reset_credits") if current else None,
        "configured_max_concurrent": policy.max_concurrent,
        "max_concurrent": 1 if policy.enabled else policy.max_concurrent, "ready_at": None,
    }
    hard_limit = observation.get("ordinary_usage_allowed") is False and current
    if not windows:
        status |= {"discretionary": False, "reason": "allowance telemetry unavailable"}
    else:
        longest = windows[0]
        duration = longest["duration_minutes"] * 60
        seconds_left = longest["resets_at"] - now
        elapsed = max(0, duration - seconds_left)
        fraction = elapsed / duration
        use_curve = policy.enabled and not override and speed != 100
        spending_limit = 100 - target if policy.enabled else 100
        # Compare the same percentages the operator sees on the dial.
        plan = round(spending_limit * paced_fraction(fraction, status["speed_position"])
                     if use_curve else spending_limit, DIAL_PERCENT_DECIMALS)
        used = longest["used_percent"]
        remaining = 100 - used
        displayed_used = round(used, DIAL_PERCENT_DECIMALS)
        curve_headroom = round(plan - displayed_used, DIAL_PERCENT_DECIMALS)
        within_pace = curve_headroom > 0 and remaining > target
        short_headroom = all(window["used_percent"] < 97 for window in windows[1:])
        status |= {
            "pacing_elapsed_fraction": fraction,
            "ideal_used_percent": plan,
            "used_percent": displayed_used,
            "catch_up_percent": max(0, curve_headroom),
            "resets_at": longest["resets_at"],
            "remaining_percent": round(100 - displayed_used, DIAL_PERCENT_DECIMALS),
            "available_percent_per_hour": round(max(0, remaining - target) / seconds_left * 3600, 2),
            "discretionary": within_pace and short_headroom,
            "reason": (
                "near a shorter account limit" if not short_headroom else
                "within pacing envelope" if within_pace else "ahead of pacing or at reserve"
            ),
        }
        if not short_headroom:
            status["ready_at"] = max(window["resets_at"] for window in windows[1:] if window["used_percent"] >= 97)
        if use_curve and not within_pace:
            next_visible_plan = displayed_used + 0.5 * 10 ** -DIAL_PERCENT_DECIMALS
            if remaining <= target or next_visible_plan >= spending_limit:
                ready = longest["resets_at"]
            elif 0 < status["speed_position"] < 100:
                elapsed_needed = 1 - paced_fraction(1 - next_visible_plan / spending_limit, status["speed_position"])
                ready = longest["resets_at"] - duration * (1 - elapsed_needed)
            else:
                ready = longest["resets_at"]
            status["ready_at"] = max(ready, status["ready_at"] or 0)
    if (override or not policy.enabled) and not paused:
        status |= {"discretionary": True, "reason": "operator override" if override else "pacing disabled"}
    if paused:
        status |= {"discretionary": False, "reason": "paused by operator"}
    if hard_limit or any(window["used_percent"] >= 100 for window in windows):
        status |= {"discretionary": False, "reason": "provider account limit", "hard_limit": True}
    else:
        status["hard_limit"] = False
    status["admission_stopped"] = status["hard_limit"] or paused
    if status["hard_limit"]:
        status["ready_at"] = max(
            (window["resets_at"] for window in windows if window["used_percent"] >= 100), default=None,
        )
    if not status["admission_stopped"]:
        if speed == 0:
            status |= {"admission_stopped": True, "discretionary": False, "reason": "stopped by operator"}
        elif policy.enabled and target > 0 and not windows:
            status |= {"admission_stopped": True, "discretionary": False, "reason": "reset target requires fresh telemetry"}
        elif policy.enabled and windows and remaining <= target:
            status |= {"admission_stopped": True, "discretionary": False, "reason": "reset target reached"}
        elif speed == 100 and not paused:
            status |= {"discretionary": True, "reason": "full speed"}
    if windows:
        spendable = [
            remaining - target if policy.enabled else remaining,
            *(100 - window["used_percent"] for window in windows[1:]),
        ]
        if use_curve:
            spendable.append(curve_headroom)
            if curve_headroom <= 0:
                status["admission_stopped"] = True
        headroom = max(0, min(spendable))
        status["available_now_percent"] = round(headroom, 2) if status["discretionary"] else 0
        status["max_concurrent"] = min(policy.max_concurrent, 1 + int(headroom / HEADROOM_PER_EXTRA_TURN))
    if status["discretionary"] or paused or speed == 0:
        status["ready_at"] = None
    return status


def occupancy(token_usage: dict) -> tuple[int, int] | None:
    last = token_usage.get("last") or {}
    used, window = last.get("totalTokens"), token_usage.get("modelContextWindow")
    if type(used) is int and type(window) is int and used >= 0 and window > 0:
        return used, window
    return None
