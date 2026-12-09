"""Shared exclusion for editor and legacy review writes."""
from functools import wraps
from inspect import signature

from fastapi import HTTPException

from .jobs import EpisodeBusyError


def exclusive_edit(handler):
    @wraps(handler)
    def guarded(*args, **kwargs):
        request = kwargs["request"]
        try:
            with request.app.state.job_manager.edit_episode(kwargs["episode_id"]):
                return handler(*args, **kwargs)
        except EpisodeBusyError as exc:
            raise HTTPException(409, "Episode is busy. Wait for the current operation to finish.") from exc
    guarded.__signature__ = signature(handler, eval_str=True)
    return guarded
