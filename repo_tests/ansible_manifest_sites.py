# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Which manifests each ansible pip site provisions: the declared half of ``ansible_manifest_resolution``.

Only data and the reasons for it. The walk that checks it against the tree is in that module.
"""

from __future__ import annotations

from typing import Dict, NamedTuple, Tuple

# The manifests sites resolve to. Repo-relative, and every one of them is read by
# `requirement_files()` in the parity test, so a rename that misses this file
# fails `test_every_declared_manifest_exists` rather than resolving to nothing.
AI_STACK = "autobot-infrastructure/shared/docker/ai-stack/requirements-ai.txt"
BACKEND = "autobot-backend/requirements.txt"
BACKEND_MEDIA = "autobot-backend/requirements-media.txt"
BROWSER = "autobot-browser-worker/requirements.txt"
NPU = "autobot-npu-worker/requirements.txt"
NPU_DOCKER = "autobot-infrastructure/autobot-npu-worker/docker/requirements-npu.txt"
TTS = "autobot-tts-worker/requirements.txt"
GPU_TORCH = "requirements-gpu-torch.txt"
GPU = "requirements-gpu.txt"
GPU_FAISS = "requirements-gpu-faiss.txt"
ROOT_REQUIREMENTS = "requirements.txt"

# Not a path: the one resolution that legitimately spans the whole tree. Used by
# `roles/dependency_patching`, whose `update-venv.yml` upgrades the constrained
# packages in EVERY autobot venv on the host, so what it installs must contradict
# no manifest (its own map of floors is empty since #23870). Written as an explicit resolution rather than as the
# default, which is exactly the difference #15629 is about.
EVERY_MANIFEST = "<every manifest in the tree>"


class Resolution(NamedTuple):
    """The manifests one declaration site provisions, and why those."""

    manifests: tuple[str, ...]  # () means no manifest feeds this environment
    reason: str
    # Packages this site versions that its own manifests do not declare at all.
    # The union hid these behind another component's text; naming them here keeps
    # an unanchored floor visible without pretending it is a divergence.
    unanchored: tuple[str, ...] = ()


_ROLES = "autobot-slm-backend/ansible/roles"
_INVENTORY = "autobot-slm-backend/ansible/inventory/group_vars"

# Keyed by (ansible file, environment) -- the environment being the pip task's
# `virtualenv:` text verbatim, its `executable:` when it installs outside a venv,
# or "" for the three shapes that declare packages without a task (group_vars
# `packages.python`, `python_security_updates`, `*_python_packages`).
SITE_MANIFESTS: dict[tuple[str, str], Resolution] = {
    (f"{_INVENTORY}/aiml.yml", ""): Resolution(
        (AI_STACK,),
        "deploy-aiml.yml runs roles/ai-stack, which installs this group's venv from the ai-stack "
        "manifest; the list itself is dormant and states no versions (#15596, #15621)",
    ),
    (f"{_INVENTORY}/backend.yml", ""): Resolution(
        (BACKEND,),
        "roles/backend installs the backend venv from the filtered copy of autobot-backend's "
        "manifest, which `backend.python.packages_file` names (#15596, #15621)",
    ),
    (f"{_INVENTORY}/browser.yml", ""): Resolution(
        (BROWSER,),
        "roles/browser provisions this group and the worker venv installs from the browser "
        "worker's own manifest (#15596, #15621)",
    ),
    (f"{_ROLES}/agent_config/tasks/openvino.yml", "{{ venv_dir }}"): Resolution(
        (ROOT_REQUIREMENTS,),
        "roles/agent_config/tasks/python_deps.yml installs {{ project_root }}/{{ requirements_file }} "
        "-- the deployed repo-root manifest -- into this same venv",
    ),
    (f"{_ROLES}/agent_config/tasks/playwright.yml", "{{ venv_dir }}"): Resolution(
        (ROOT_REQUIREMENTS,),
        "same venv as python_deps.yml, which installs the deployed repo-root manifest",
    ),
    (f"{_ROLES}/agent_config/tasks/python_env.yml", "{{ venv_dir }}"): Resolution(
        (ROOT_REQUIREMENTS,),
        "same venv as python_deps.yml, which installs the deployed repo-root manifest",
    ),
    (f"{_ROLES}/ai-stack/tasks/main.yml", "{{ ai_install_dir }}/venv"): Resolution(
        (AI_STACK,),
        "the role copies the ai-stack manifest to the install dir, filters it through "
        "scripts/build-filtered-requirements.sh and installs the result into this venv (#14272, #14809)",
    ),
    (f"{_ROLES}/backend/tasks/main.yml", "{{ backend_code_dir }}/venv"): Resolution(
        (BACKEND, BACKEND_MEDIA, GPU, GPU_FAISS),
        "filters autobot-backend/'s manifest into the venv, then the optional media libraries in a step that only "
        "warns (#23661), and two of the repo-root GPU manifests on a GPU host (#11134, #10288, #15163)",
    ),
    (f"{_ROLES}/backend/tasks/gpu_torch_install.yml", "{{ backend_code_dir }}/venv"): Resolution(
        (GPU_TORCH,),
        "the CUDA torch manifest on a GPU host, in its own file that the builtin update runs too (#15162, #23757)",
    ),
    # #15684: the role's own pip task moved from a `name:` list to reading
    # autobot-browser-worker/requirements.txt (with chdir, #15733), so it no
    # longer carries a `name:` and is not a declaration site at all -- both
    # this role and update-all-nodes.yml now read the manifest, resolved
    # mechanically by derived_bindings() below, with no table entry needed.
    (f"{_ROLES}/common/tasks/main.yml", "pip3"): Resolution(
        (),
        "bootstraps pip/setuptools/wheel on the system interpreter before any component venv "
        "exists; no manifest feeds it, and it names no versions",
    ),
    (f"{_ROLES}/dependency_patching/tasks/update-venv.yml", "{{ host_venv_path }}"): Resolution(
        (EVERY_MANIFEST,),
        "the task that upgrades the constrained packages, once per venv the role finds on the host",
    ),
    (f"{_ROLES}/npu-worker/tasks/main.yml", "{{ npu_install_dir }}/venv"): Resolution(
        (NPU, NPU_DOCKER),
        "#15671: the role installs the worker manifest into this venv itself, in one pip "
        "invocation with -c constraints/shared.txt, so nothing is declared here that the "
        "manifest does not carry; update-all-nodes.yml installs the same file",
    ),
    (f"{_ROLES}/redis/tasks/chromadb.yml", "{{ chromadb_install_dir }}/venv"): Resolution(
        (BACKEND, AI_STACK),
        "the standalone ChromaDB service venv has no manifest of its own, so the floor is bound to "
        "the two manifests whose components read this instance, as the site states (#15598)",
    ),
    (f"{_ROLES}/slm_agent/defaults/main.yml", ""): Resolution(
        (),
        "the agent venv is fed from autobot_shared/pyproject.toml's dependency set, not from a "
        "requirements manifest; the list names no versions (#14278, #12142)",
    ),
    (f"{_ROLES}/slm_agent/tasks/main.yml", "{{ slm_agent_venv }}"): Resolution(
        (),
        "installs slm_agent_python_packages, whose versions come from autobot_shared/pyproject.toml",
    ),
    (f"{_ROLES}/tts-worker/tasks/main.yml", "{{ tts_install_dir }}/venv"): Resolution(
        (TTS,),
        "the role populates the worker venv itself and never installs the worker's manifest, so the "
        "floors here are that manifest's text by intent rather than by a task (#15598). #15660 "
        "added pocket-tts and scipy to that manifest, so every floor here now has an anchor",
    ),
    (f"{_ROLES}/tts-worker/tasks/watermark_packages.yml", "{{ tts_install_dir }}/venv"): Resolution(
        (TTS,),
        "installs the watermark packages into the existing (asserted) worker venv, named as templates read from "
        "that manifest by tasks/manifest_requirements.yml (#23316), so no floor here can disagree with it",
    ),
}

#: Venvs the ansible tree fills from BOTH shapes, with the reason each is not
#: yet one. Asserted by exact set equality and shrink-only, the same contract as
#: `unanchored` above: a venv that starts being filled two ways fails, and an
#: entry left behind after its venv was fixed fails just as loudly.
#:
#: #15671 removed `/opt/autobot/autobot-npu-worker/venv` from this record by
#: moving `roles/npu-worker`'s two inline lists into the worker's manifest and
#: installing from it. The three below are #15684.
MULTI_SOURCE_VENVS: dict[str, str] = {
    "/opt/autobot/venv": (
        "#15684 decision, not a backlog note: roles/agent_config/python_deps.yml installs the "
        "deployed repo-root manifest and roles/backend_services installs "
        "/opt/autobot/app/requirements.txt (the same manifest, deployed a second way), while "
        "roles/agent_config's openvino.yml and playwright.yml add bare `name:` lists to the same "
        "venv. Left multi-source rather than moved: root requirements.txt is `-r`-included by "
        "autobot-backend/requirements.txt:66, so declaring openvino or playwright there would pull "
        "an NPU runtime and a headless-browser stack into the backend's venv too, and nothing in "
        "autobot-backend imports either. ai-stack and the browser worker's venv were the other two "
        "named at #15684's filing; both are now single-source."
    ),
}

#: Shared reasons, so nine entries do not become nine chances to word one fact
#: three different ways.
_AGENT_CONFIG = "python_deps.yml installs it here, from a path of two vars the walk cannot resolve"
_CHROMADB = "the standalone ChromaDB venv has no manifest; bound to its readers' by intent (#15598)"

#: Declared bindings the ansible walk cannot derive, with the reason each is
#: real anyway. Shrink-only: if the wiring for one ever becomes derivable, the
#: entry must go, and `test_no_logical_only_exception_is_stale` fails while it
#: lingers.
#:
#: Without this list the containment check is one-directional -- it catches a
#: manifest the tree installs and the table omits, but not a manifest the table
#: names after its install task is deleted. A declared entry that quietly stops
#: being true is the drift this module exists to prevent, so the reverse has to
#: be asserted too, and the genuine exceptions named rather than tolerated.
#:
#: It went from one entry to ten in #15671, and not one of the nine is new
#: drift. The reverse check used to SKIP any site the walk derived nothing for,
#: so it could not tell a structurally underivable binding from one whose
#: install task had been deleted -- deriving nothing is exactly what both look
#: like. Dropping that skip is what makes a vanished binding fail, and it is
#: what obliges every underivable-but-real binding to be named here rather than
#: to pass in silence.
LOGICAL_ONLY: Dict[Tuple[str, str], str] = {
    (f"{_ROLES}/npu-worker/tasks/main.yml", NPU_DOCKER): "delivered by the NPU worker image build, not a pip task",
    (f"{_INVENTORY}/aiml.yml", AI_STACK): "installed by roles/ai-stack; a group_vars list is not a pip task",
    (f"{_INVENTORY}/backend.yml", BACKEND): "installed by roles/backend, filtered; this list is not a pip task",
    (f"{_INVENTORY}/browser.yml", BROWSER): "installed by roles/browser; this list is not a pip task",
    (f"{_ROLES}/agent_config/tasks/openvino.yml", ROOT_REQUIREMENTS): _AGENT_CONFIG,
    (f"{_ROLES}/agent_config/tasks/playwright.yml", ROOT_REQUIREMENTS): _AGENT_CONFIG,
    (f"{_ROLES}/agent_config/tasks/python_env.yml", ROOT_REQUIREMENTS): _AGENT_CONFIG,
    (f"{_ROLES}/redis/tasks/chromadb.yml", BACKEND): _CHROMADB,
    (f"{_ROLES}/redis/tasks/chromadb.yml", AI_STACK): _CHROMADB,
    (f"{_ROLES}/tts-worker/tasks/main.yml", TTS): "the role fills this venv from name: lists and never installs it",
    (f"{_ROLES}/tts-worker/tasks/watermark_packages.yml", TTS): "the venv is filled from name: lists only",
}
