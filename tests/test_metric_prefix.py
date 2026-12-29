"""ADR 0013: a customer component's metric prefix comes from its approved id, is checked at G4 and is
written into the new repo once, as a literal its code reads."""

from __future__ import annotations

import pytest

from valxel_sdlc.provisioning import give_identity
from valxel_sdlc.repo_policy import check_proposal, metric_prefix


@pytest.mark.parametrize(("component", "prefix"), [("emr-notes", "emr_notes"), ("farm.yield-v2", "farm_yield_v2"),
                                                   ("Ledger", "ledger")])
def test_the_prefix_is_the_id_normalized(component, prefix):
    assert metric_prefix(component) == prefix


@pytest.mark.parametrize("component", ["valxel", "valxel-api", "http", "jvm-tools", "otel_bridge", "kafka",
                                       "9lives", "a" * 41, "emr notes", ""])
def test_reserved_and_invalid_prefixes_are_refused(component):
    with pytest.raises(ValueError):
        metric_prefix(component)


POLICY = {"org": "acme", "prefix": "", "pattern": r"^[a-z][a-z0-9.-]+$", "max_length": 100, "roles": ["provider"]}


def _proposal(name):
    return {"name": f"acme/{name}", "role": "provider", "adr": "ADR-1", "purpose": "x"}


def test_g4_refuses_a_reserved_name_and_one_that_collides_after_normalizing():
    found = check_proposal(POLICY, [_proposal("valxel-api"), _proposal("emr.notes"), _proposal("emr-ledger")],
                           {"acme/emr-notes"})
    assert any("valxel-api" in f and "belongs to the platform" in f for f in found)
    assert any("acme/emr.notes" in f and "emr_notes_" in f and "acme/emr-notes" in f for f in found)
    assert not any("emr-ledger" in f for f in found)
    # Two new repos that normalize alike collide with each other too.
    assert any("emr_x_" in f for f in check_proposal(POLICY, [_proposal("emr-x"), _proposal("emr.x")], set()))


class _Gh:
    def __init__(self, files):
        self.files, self.put = files, {}

    def get_file(self, *, repo, path, ref):
        return self.files.get(path)

    def put_file(self, *, repo, branch, path, content, message):
        self.put[path] = content


def test_the_new_repo_gets_its_name_and_its_metric_prefix_as_literals():
    gh = _Gh({".valxel/identity": "src/job/component.py\njob.yaml\n",
              "src/job/component.py": 'COMPONENT = "template-job"\nMETRIC_PREFIX = "template_job"\n',
              "job.yaml": "name: template-job\n"})
    give_identity(gh, "acme/emr-nightly", "valxel-platform/template-job", "emr-nightly", "main", "F-1")
    assert gh.put["src/job/component.py"] == 'COMPONENT = "emr-nightly"\nMETRIC_PREFIX = "emr_nightly"\n'
    assert gh.put["job.yaml"] == "name: emr-nightly\n"


def test_a_component_name_g4_should_have_refused_fails_the_step_instead_of_emitting_it():
    gh = _Gh({".valxel/identity": "metric-prefix.txt\n", "metric-prefix.txt": "template_service\n"})
    with pytest.raises(ValueError):
        give_identity(gh, "acme/valxel-api", "valxel-platform/template-service", "valxel-api", "main", "F-1")
    assert gh.put == {}
