"""Mutation identities and boolean intent must survive HTTP parsing unchanged."""
import pytest
from pydantic import ValidationError

from thor_cli.web_models import SessionImport, SessionRename


def test_mutation_counters_reject_coercion():
    for model, extra in ((SessionRename, {}), (SessionImport, {'sessions': []})):
        for value in (True, False, '0', 1.0, -1):
            with pytest.raises(ValidationError):
                model(request_id='edit', expected_revision=value, **extra)
    for value in (True, '1', 1.0, -1):
        with pytest.raises(ValidationError):
            SessionRename(request_id='edit', expected_revision=0, expected_generation=value)
    assert SessionRename(expected_revision=3, expected_generation=2).expected_revision == 3


def test_sidebar_flags_reject_coercion():
    for field in ('archived', 'hidden', 'pinned', 'unread'):
        for value in (0, 1, 'false', 'true'):
            with pytest.raises(ValidationError):
                SessionRename(**{field: value})
        assert getattr(SessionRename(**{field: False}), field) is False


def test_project_membership_tri_state_parsing():
    assigned = SessionRename(project_membership={'state': 'assigned', 'project_id': 'p1'})
    assert assigned.project_membership.model_dump(exclude_none=True) == {
        'state': 'assigned', 'project_id': 'p1'}
    assert SessionRename(project_membership={'state': 'detached'}).project_membership.state == 'detached'
    assert SessionRename(project_membership={'state': 'auto'}).project_membership.state == 'auto'
    assert 'project_membership' not in SessionRename().model_fields_set
    with pytest.raises(ValidationError):
        SessionRename(project_membership={'state': 'bogus'})
    with pytest.raises(ValidationError):
        SessionRename(project_membership={'state': 'auto', 'extra': 1})
