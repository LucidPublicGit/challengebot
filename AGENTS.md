# ChallengeBot agent notes

## Git & Repository Rules
- Use `LucidPublicGit` only. Remote: `https://LucidPublicGit@github.com/LucidPublicGit/challengebot.git`.
- Commits must use `LucidPublicGit` and its noreply email. Use the `gh` account router or a per-command `LucidPublicGit` token (`GH_TOKEN=$(gh auth token --user LucidPublicGit)`).
- Never commit `.env`, credentials, database files, real user data, or Tailscale state.
- Retain existing public history; never force-push.

## Deployment
- The always-on deployment runs on the **Mac mini**. After application code changes, build and restart there with `docker-compose.yml` plus `compose.mac.yaml`, preserving local data/configuration.
- Do not start the retired Windows Docker stack.

## Automated Testing & Async Agent Runs (Local & Remote Agents)
- **Linux / Antigravity Remote Agents environment setup (matches CI):**
  ```bash
  sudo apt-get update && sudo apt-get install -y fonts-dejavu-core fonts-noto-cjk
  python -m pip install -r requirements.txt pytest
  ```
- **Run test suite:**
  ```bash
  python -m pytest tests
  ```
- **Optional dependency audit:**
  ```bash
  python -m pip_audit -r requirements.txt
  ```
- **Branch & PR hygiene for async runs:**
  - Work on a dedicated feature/fix branch (never push directly to `main` from automated runs).
  - Verify `python -m pytest tests` passes before finishing.
  - Never auto-merge—open a PR or report the branch/diff for user review.
