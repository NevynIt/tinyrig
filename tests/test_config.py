from pathlib import Path
import shutil

import pytest

from tinyrig.config import load

PLANNING = Path(__file__).resolve().parents[1] / "examples/architecture-planning"

FACTORY = '''
schema_version = 1
[factory]
name = "sample"
version = "1"
[common]
culture = "Work within approved scope."
protocol = "Use the task board."
[fragments]
validation = "Verify behavior before reporting."
[skills.contract]
description = "Contracts"
instructions = "Read the interface before writing."
[skills.internal]
description = "Internal"
instructions = "Unrelated procedure."
[templates.strategist]
base_prompt = "Product strategy only."
capabilities = ["message", "task_read"]
[templates.manager]
base_prompt = "Plan and verify work."
capabilities = ["message", "task_manage"]
[templates.implementer]
parameters = ["module"]
base_prompt = "Implement the module at ${module}."
capabilities = ["message", "file_read", "file_write", "build"]
read = ["docs"]
write = ["${module}"]
skills = ["contract"]
fragments = ["validation"]
'''
PROJECT = '''
schema_version = 1
[project]
name = "Fixture"
factory = "sample"
factory_version = "1"
repository = "."
instructions = "Preserve the public interface."
[seats.strategist]
template = "strategist"
[seats.project_manager]
template = "manager"
[seats.alpha]
template = "implementer"
module = "modules/a"
instructions = "Own alpha conversion."
[seats.beta]
template = "implementer"
module = "modules/b"
'''


@pytest.fixture
def config_files(tmp_path):
    for directory in ("docs", "modules/a", "modules/a/tests", "modules/b"):
        (tmp_path / directory).mkdir(parents=True, exist_ok=True)
    factory, project = tmp_path / "factory.toml", tmp_path / "project.toml"
    factory.write_text(FACTORY)
    project.write_text(PROJECT)
    return factory, project


def test_legacy_allowance_settings_are_ignored(config_files):
    _, project = config_files
    project.write_text(PROJECT + "\n[budget]\nminimum_remaining = 20\ntolerance = 4\nremaining_at_reset = 6\n")
    budget = load(*config_files).budget
    assert budget.remaining_at_reset == 6
    assert not hasattr(budget, "minimum_remaining")
    assert not hasattr(budget, "tolerance")


def test_local_inference_requires_an_explicit_loopback_provider(config_files):
    factory, project = config_files
    factory.write_text(FACTORY.replace('[templates.implementer]', '[templates.implementer]\nmodel = "local-evidence"'))
    pilot = PROJECT.replace('[seats.alpha]', '[seats.alpha]\nlocal = true')
    project.write_text(pilot)
    with pytest.raises(ValueError, match="endpoint"):
        load(*config_files)
    block = '\n[local_inference]\nurl = "{}"\nmax_concurrent = 4\ncontext_tokens = 65536\n'
    project.write_text(pilot + block.format("http://127.0.0.1:39188/v1"))
    compiled = load(*config_files)
    assert compiled.seats["alpha"].local and not compiled.seats["beta"].local
    assert compiled.local_inference.context_tokens == 65536
    assert not compiled.local_inference.unix_socket
    project.write_text(pilot + block.format("http://127.0.0.1:39188/v1") + "unix_socket = true\n")
    assert load(*config_files).local_inference.unix_socket
    project.write_text(pilot + block.format("https://example.com/v1"))
    with pytest.raises(ValueError, match="loopback"):
        load(*config_files)


def test_compiles_role_and_provenance(config_files):
    project = load(*config_files)
    alpha = project.seats["alpha"]
    assert alpha.name != project.seats["beta"].name
    for seat in project.seats.values():
        assert "Prove the happy path first." in seat.prompt
        assert "the relevant acceptance checks pass." in seat.prompt
    assert "Before each unfamiliar piece of work, research it online." in alpha.prompt
    assert "Take reasonable risks within approved work and your sandbox." in alpha.prompt
    assert alpha.write == (project.repository / "modules/a",)
    assert alpha.shell and not project.seats["project_manager"].shell
    assert "You coordinate tasks for the project." in project.seats["project_manager"].prompt
    assert "You coordinate tasks for the project." not in alpha.prompt
    assert "Implement the module at modules/a." in alpha.prompt
    assert "Own alpha conversion." in alpha.prompt
    assert "Plan and verify work." not in alpha.prompt
    assert "Unrelated procedure." not in alpha.prompt
    assert "Read the interface before writing." not in alpha.prompt
    assert [skill.name for skill in alpha.skills] == ["contract"]
    assert project.inspect("alpha")["provenance"]["factory_path"] == str(config_files[0])
    compiled = project.inspect("alpha")
    assert [layer["source"] for layer in compiled["prompt_layers"]] == [
        "factory.templates.implementer.base_prompt",
        "factory.common.culture",
        "factory.common.protocol",
        "factory.fragments.validation",
        "project.project.instructions",
        "project.seats.alpha.instructions",
        "tinyrig.seat_identity",
        "tinyrig.file_permissions",
        "tinyrig.shell_workspace",
        "tinyrig.working_style",
        "tinyrig.routing_protocol",
    ]
    assert "\n\n".join(layer["text"] for layer in compiled["prompt_layers"]) == compiled["base_prompt"]
    assert compiled["skills"][0]["instructions"] == "Read the interface before writing."
    assert compiled["runtime_context"]


def test_project_can_set_seat_priority(config_files):
    _, path = config_files
    path.write_text(PROJECT.replace('module = "modules/a"', 'module = "modules/a"\npriority = 45'))
    seats = load(*config_files).seats
    assert seats["alpha"].priority == 45 and seats["beta"].priority == 0
    assert seats["strategist"].priority == 30 and seats["project_manager"].priority == 10


def test_project_can_narrow_permissions(config_files):
    factory, path = config_files
    path.write_text(PROJECT.replace('module = "modules/a"', '''
module = "modules/a"
write = ["modules/a/tests"]
read = []
skills = []
capabilities = ["message", "file_write"]
'''))
    seat = load(factory, path).seats["alpha"]
    assert seat.write[0].name == "tests"
    assert not seat.shell and not seat.read and not seat.skills


def test_image_generation_is_an_explicit_cloud_seat_grant(config_files):
    factory, project = config_files
    opt_in = PROJECT.replace('[seats.alpha]', '[seats.alpha]\nimage_generation = true')
    project.write_text(opt_in)
    with pytest.raises(ValueError, match="requires the corresponding template capability"):
        load(*config_files)
    factory.write_text(FACTORY.replace('"file_write", "build"', '"file_write", "build", "image_generation"'))
    compiled = load(*config_files)
    assert compiled.inspect("alpha")["permissions"]["image_generation"]
    assert not compiled.inspect("beta")["permissions"]["image_generation"]
    factory.write_text(factory.read_text().replace('[templates.implementer]',
                                                   '[templates.implementer]\nmodel = "local-test"'))
    project.write_text(opt_in.replace('image_generation = true', 'image_generation = true\nlocal = true')
                       + '\n[local_inference]\nurl = "http://127.0.0.1:39188/v1"\n')
    with pytest.raises(ValueError, match="Disable Codex image generation for local seats"):
        load(*config_files)


@pytest.mark.parametrize(("old", "new", "error"), [
    ('factory_version = "1"', 'factory_version = "2"', "requires factory"),
    ('module = "modules/b"', 'module = "modules/a/tests"', "conflicting writable ownership"),
    ('module = "modules/b"', 'module = "../outside"', "repository-relative"),
    ('module = "modules/b"', 'module = ".git"', "unprotected"),
    ('module = "modules/b"', 'module = "modules/b"\nwrite = ["docs"]', "exceed"),
    ('module = "modules/b"', 'module = "modules/b"\nskills = ["internal"]', "skill selection"),
    ('module = "modules/b"', 'module = "modules/b"\ncapabilities = ["web_search"]', "expanded"),
    ('module = "modules/b"', 'module = "modules/b"\neffort = "ultra"', "reasoning effort"),
    ('module = "modules/b"', 'module = "missing"', "missing"),
])
def test_config_rejects_invalid_or_expanding_definitions(config_files, old, new, error):
    factory, path = config_files
    path.write_text(PROJECT.replace(old, new))
    with pytest.raises(ValueError, match=error):
        load(factory, path)


def test_config_rejects_symlink_bindings(config_files):
    factory, path = config_files
    (path.parent / "linked").symlink_to(Path("modules/b"), target_is_directory=True)
    path.write_text(PROJECT.replace('module = "modules/b"', 'module = "linked"'))
    with pytest.raises(ValueError, match="symbolic link"):
        load(factory, path)


def test_shipped_factory_binds_to_a_distinct_project(tmp_path):
    root = Path(__file__).resolve().parents[1]
    shipped = load(root / "factory.toml", root / "examples/two-modules/project.toml")
    for directory in ("design/contracts", "handbook", "components/conversion"):
        (tmp_path / directory).mkdir(parents=True)
    project_file = tmp_path / "project.toml"
    project_file.write_text(f"""
schema_version = 1
[project]
name = "Unit Mapper"
factory = "{shipped.factory}"
factory_version = "{shipped.factory_version}"
repository = "."
inbox_seat = "product"
manager_seat = "delivery"
[paths]
interfaces = "design/contracts"
documentation = "handbook"
[seats.product]
template = "strategist"
[seats.delivery]
template = "project_manager"
[seats.conversion]
template = "implementer"
module_path = "components/conversion"
""")
    rebound = load(root / "factory.toml", project_file)
    assert rebound.name != shipped.name
    assert rebound.factory_path == shipped.factory_path
    assert rebound.seats["conversion"].write == (tmp_path / "components/conversion",)
    assert rebound.inbox_seat == "product" and rebound.manager_seat == "delivery"
    assert "Send the approved objective ID, scope and conditions to delivery." in rebound.seats["product"].prompt
    assert "Send operator questions and updates through product" in rebound.seats["delivery"].prompt


def test_planning_example_combines_assignments_without_expanding_grants():
    project = load(PLANNING / "factory.toml", PLANNING / "project.toml")
    architect = project.seats["architect"]
    assert project.inbox_seat == project.manager_seat == "architect"
    assert set(project.seats) == {"architect", "reviewer", "researcher"}
    assert architect.prompt.startswith("Own the design and plan.")
    assert "You are the operator's Inbox contact." in architect.prompt
    assert "You coordinate tasks for the project." in architect.prompt
    assert architect.prompt.count("You can inspect any seat’s delivery queue.") == 1
    assert "Send the approved objective ID" not in architect.prompt
    assert "through architect" not in architect.prompt and "to architect" not in architect.prompt
    assert [skill.name for skill in architect.skills] == ["tinyrig_operator_guide"]
    assert [layer.source for layer in architect.prompt_layers].count("tinyrig.routing_protocol") == 1
    assert {seat.name for seat in project.seats.values() if seat.web_search} == {"researcher"}
    for seat in project.seats.values():
        assert not {"build", "bench", "bench_shell", "environment_setup", "git_commit"} & seat.capabilities
        assert set(seat.read) == {PLANNING / path for path in ("design", "plans", "reviews", "research")}
    assert architect.write == (PLANNING / "design", PLANNING / "plans")
    assert project.seats["reviewer"].write == (PLANNING / "reviews",)
    assert project.seats["researcher"].write == (PLANNING / "research",)


@pytest.mark.parametrize(("capabilities", "error"), [
    ('["task_manage"]', "Inbox seat must be declared with message capability"),
    ('["message"]', "task coordinator must be declared with task_manage capability"),
])
def test_combined_seat_requires_both_explicit_grants(tmp_path, capabilities, error):
    directory = shutil.copytree(PLANNING, tmp_path / "planning")
    project = directory / "project.toml"
    project.write_text(project.read_text().replace('template = "architect"',
                                                   f'template = "architect"\ncapabilities = {capabilities}'))
    with pytest.raises(ValueError, match=error):
        load(directory / "factory.toml", project)


def test_only_configured_coordinator_can_receive_task_manage(tmp_path):
    directory = shutil.copytree(PLANNING, tmp_path / "planning")
    factory = directory / "factory.toml"
    factory.write_text(factory.read_text().replace('"task_report",', '"task_report", "task_manage",'))
    with pytest.raises(ValueError, match="only the task coordinator may have task_manage"):
        load(factory, directory / "project.toml")
