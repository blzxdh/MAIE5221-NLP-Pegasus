import pytest
from types import SimpleNamespace

from camel.societies.workforce.utils import TaskAssignment
from camel.tasks import Task

from mas.orchestration.assignments import validate_plan
from mas.scenarios import load_scenario


@pytest.mark.parametrize("allow_search", [False, True])
def test_role_brief_maps_profiles_without_changing_role_names(tmp_path, allow_search):
    brief = tmp_path / "01_role_initialization.md"
    brief.write_text(
        "# Classroom rehearsal\n\n"
        "| Agent ID | Role |\n|---|---|\n"
        "| `lead` | Technical Lead |\n| `dev` | Software Developer |\n| `writer` | Reporter |\n\n"
        "## Technical Lead (lead)\n\n```text\nCoordinate the team.\n```\n\n"
        "## Software Developer (dev)\n\nImplement and test the application.\n\n"
        "## Reporter (writer)\n\n```text\nInvestigate and document the facts.\n```\n",
        encoding="utf-8-sig",
    )

    settings = load_scenario(brief, allow_search=allow_search)
    lead, developer, reporter = settings.agents.values()
    assert (lead.role, lead.kind, lead.needs_sandbox) == ("Technical Lead", "planner", False)
    assert lead.prompt == "Coordinate the team."
    assert (developer.role, developer.kind, developer.network) == ("Software Developer", "coder", False)
    assert developer.prompt == "Implement and test the application."
    assert (reporter.role, reporter.kind, reporter.network) == (
        "Reporter", "searcher" if allow_search else "filer", allow_search,
    )
    assert all(not agent.secrets for agent in settings.agents.values())
    assert settings.sandbox.get("retrieval_provider") == ("deepseek" if allow_search else None)
    assert bool(settings.sandbox.get("research_uses_supplied_materials")) is not allow_search
    if not allow_search:
        hosted = load_scenario(brief, search_provider="deepseek")
        assert hosted.sandbox["retrieval_provider"] == "deepseek"
        assert hosted.agents["writer"].kind == "searcher" and hosted.agents["writer"].network
        assert not hosted.agents["dev"].network


def test_role_brief_reports_missing_role_section(tmp_path):
    brief = tmp_path / "01_role_initialization.md"
    brief.write_text(
        "| Agent ID | Role |\n|---|---|\n| `lead` | Technical Lead |\n| `qa` | Test Engineer |\n\n"
        "## Technical Lead (lead)\n\nLead the team.\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="成员缺少职责段落：qa"):
        load_scenario(brief)


@pytest.mark.parametrize("allow_search", [False, True])
def test_research_assessment_and_delivery_find_registered_roles_and_wait_for_inputs(tmp_path, allow_search):
    brief = tmp_path / "roles.md"
    brief.write_text(
        "## Team Lead (lead)\n\nCoordinate the team.\n\n"
        "## Research Analyst (analyst)\n\nGather evidence.\n\n"
        "## Risk Manager (risk)\n\nAssess the risks of the evidence-based options.\n\n"
        "## Marketing Specialist (writer)\n\nPrepare the user-facing deliverable.\n",
        encoding="utf-8",
    )
    team = load_scenario(brief, allow_search=allow_search).agents
    assert (team["analyst"].kind, team["analyst"].network) == (
        "searcher" if allow_search else "filer", allow_search,
    )
    assert team["risk"].kind == "filer" and not team["risk"].network
    assert team["writer"].kind == "coder" and not team["writer"].network
    runtimes = {aid: SimpleNamespace(agent_id=aid, config=team[aid]) for aid in ("analyst", "risk", "writer")}
    tasks = [
        Task(id="sources-a", content="[research] Gather evidence on costs."),
        Task(id="sources-b", content="[research] Gather evidence on volatility."),
        Task(id="assess", content="[assessment] Assess the options and save risk.md."),
        Task(id="delivery", content="[delivery] Generate the final report."),
    ]
    proposed = [TaskAssignment(task_id=task.id, assignee_id="analyst") for task in tasks]
    assignments = {a.task_id: a for a in validate_plan(tasks, proposed, runtimes, [])}
    assert assignments["sources-a"].dependencies == assignments["sources-b"].dependencies == []
    assert assignments["assess"].assignee_id == "risk"
    assert set(assignments["assess"].dependencies) == {"sources-a", "sources-b"}
    assert assignments["delivery"].assignee_id == "writer"
    assert assignments["delivery"].dependencies == ["assess"]
