# Operator guide — JetBrains Air

Audience: user and trainer; this file is not required agent context. Air is the preferred host. The user controls the session and its permissions; no launcher script is required.

1. Open this repository root directory as the workspace.
2. Select the Qwen Code ACP agent using orcarouter/Qwen3.8-27B-Uncensored:latest through local Ollama. IDE MCP, skills, local memory and subagents are permitted when available.
3. Start with:

    Read WORKBENCH.md and tasks/ROOT.md, then start working autonomously as sf-manager.

The session starts in `sf-manager`. The agent owns decomposition, task creation (`READY`/`BLOCKED`), and dependency-based scheduling for `tasks/ROOT.md`, continuing between completions without waiting for review. Each task records `PENDING_CHANGE`, moves to `tasks/done/`, and creates typed local commits (`[code]`, `[docs]`, `[ops]`). Local `sf-reviewer` (`local-block`) passes run at coherent milestones; frontier/user `milestone-gate` review runs on request against `tasks/done/` (with read-only XLSX audit access). There is no task deadline; the ~5-minute `STATUS.md` refresh is a recommendation, not a timeout. Stop conditions: `OBJECTIVE_COMPLETED`, user pause, or `BLOCKED` (including material ambiguity requiring clarification).

## Prepared configuration

.supervisor/air-training-profile.json is an optional prepared profile, not a globally installed agent. .qwen-home/settings.json is its local preset. File permissions cover working directories rather than a particular task ID; there is no trainer tool allowlist or prescribed shell-command spelling. Ordinary host permission handling still applies.

These prepared files do not prove that the active Air session uses them. Codex has not changed global Air configuration or restarted/operated the user's session. Applying different runtime settings may require a new session; ordinary task/rule edits can be supplied by asking the agent to reread them.

Air integration for this prepared profile has not been validated end to end. OS-level isolation remains deferred. The workbench rules require project-file access to stay within qwen; those rules are not an OS sandbox.

The old .supervisor/start-qwen-in-ide.ps1 is retained as a fallback artifact. It is not part of the interactive training workflow.

References: https://qwenlm.github.io/qwen-code-docs/en/users/configuration/settings/ and https://www.jetbrains.com/help/air/air-in-ides-manage-agents.html .
