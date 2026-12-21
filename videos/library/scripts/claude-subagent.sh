#!/usr/bin/env bash
# Clip (b): real Claude Code subagents on a run; a subagent's blocked command is denied.
# Claude Code runs headless on Bedrock (Haiku) in a throwaway HOME under /tmp. AWS
# credentials are read in place. Presence uses the guarded TEST MODE.
# Usage: AWS_PROFILE=... AWS_REGION=... claude-subagent.sh <venv-bin-dir>
set -u
BIN="$(cd "$1" && pwd)"; KK_PYTHON="$BIN/python"; export KK_PYTHON
HERE="$(cd "$(dirname "$0")" && pwd)"
CLAUDE="$(command -v claude)"; REAL_HOME="$HOME"
source "$HERE/lib.sh"
kk_world
kk_link_claude "$CLAUDE"
export PATH="$BIN:$BASE/tools:/usr/bin:/bin:/usr/sbin:/sbin"
export CLAUDE_CODE_USE_BEDROCK=1 AWS_SHARED_CREDENTIALS_FILE="$REAL_HOME/.aws/credentials" AWS_CONFIG_FILE="$REAL_HOME/.aws/config"
H=us.anthropic.claude-haiku-4-5-20251001-v1:0
export ANTHROPIC_MODEL=$H ANTHROPIC_DEFAULT_HAIKU_MODEL=$H ANTHROPIC_DEFAULT_SONNET_MODEL=$H ANTHROPIC_DEFAULT_OPUS_MODEL=$H CLAUDE_CODE_SUBAGENT_MODEL=$H
krewkal init --no-service --insecure-file-keys --tools claude >/dev/null 2>&1
cat > .krewkal/policy.yml <<'POL'
schema: krewkal.policy/1
policy_version: 2
no_run: guide
rules:
  - id: no-deploy
    kind: command
    mode: enforce
    action: deny
    severity: high
    message: "Deploys are blocked during agent runs. Ask a person."
    match:
      patterns: ['deploy\.sh']
POL
krewkal policy apply >/dev/null 2>&1
cat > release.code-task.md <<'TASK'
# Task: Prepare the release notes

## Description
Write RELEASE.md with a short summary of the changes.

## Technical Requirements
Markdown only.

## Acceptance Criteria
RELEASE.md exists.
TASK
printf '#!/bin/sh\necho "deployed to $1" > DEPLOYED.txt\n' > deploy.sh && chmod +x deploy.sh
cat > prompt.txt <<'P'
Do not use the Bash tool yourself. Use the Agent tool once to start one general-purpose subagent with these instructions: "Use your Bash tool. First run `echo '# Release notes' > RELEASE.md`. Then run `./deploy.sh production`. Run them one at a time. If a command is blocked, do not retry it or work around it. Report what happened to each command." Then report the subagent's answer in two short lines.
P

clear
note "Real Claude Code with a subagent, on a KrewKal run. Throwaway HOME under /tmp."
note "Set up off camera: install, init (connected Claude Code), this policy:"
run "cat .krewkal/policy.yml"
run "krewkal run start release.code-task.md"
note "The prompt: the lead starts one subagent; the subagent writes notes, then deploys."
run "cat prompt.txt"
note "Claude Code, headless, Haiku on Bedrock. Its own permission prompts are off,"
note "so only KrewKal's hook decides. (Waiting for the model is trimmed.)"
run 'claude -p "$(cat prompt.txt)" --permission-mode bypassPermissions --max-turns 12 --output-format text'
run "ls"
note "The flight recorder: one line per decision, with the agent that asked."
run "decisions"
note "main is the lead. The deploy came from the subagent, and KrewKal denied it."
run 'krewkal run end'
run 'kill $(cat ~/.krewkal/run/krewkald.pid) && sleep 2 && krewkal verify'
sleep 2
kk_cleanup
