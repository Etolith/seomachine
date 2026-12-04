# Contributing to SEO Machine

Thank you for helping improve `Etolith/seomachine`.

## Repository Layout

- `.agents/skills/`: Canonical Agent Skills discovered across Antigravity, Codex, Claude Code, Cursor, OpenCode, and `npx skills`.
- `.claude-plugin/`: Claude Code plugin and marketplace manifests pointing to `.agents/skills`.
- `AGENTS.md` / `CLAUDE.md`: Shared workspace instructions.
- `tests/`: Core Python unit tests (plus per-skill `tests/` directories under `.agents/skills/*/tests`).

## Guidelines

1. **Keep skills portable.** Never hardcode host-specific paths (`~/.claude`, `~/.codex`, `~/.gemini`) or customer brand facts inside `.agents/skills/`.
2. **Validate frontmatter and links.** Every skill folder under `.agents/skills/<name>/` must contain a `SKILL.md` with matching YAML `name` and a clear third-person `description`, and zero broken relative links.
3. **Keep customer data out of the repo.** Never commit `.env`, `credentials/`, private reports, or client drafts.
4. **Run tests before opening a PR:**

```bash
python3 -m unittest discover -s tests
SEO_GRAPH_SEMANTIC_MODE=lexical python3 -m unittest discover -s .agents/skills/seo-graph/tests
python3 -m unittest discover -s .agents/skills/gsc-health/tests
python3 -m unittest discover -s .agents/skills/conversion-aware-ctr/tests
python3 -m unittest discover -s .agents/skills/novel-topic-discovery/tests
```

## Reporting Issues & Opening PRs

- Check [GitHub Issues](https://github.com/Etolith/seomachine/issues) first.
- Include your agent host (Antigravity, Codex, Claude Code, Cursor, etc.), Python version, and reproduction steps.
- Open focused PRs against `main` with tests covering any Python or skill structure changes.

## License

Contributions are licensed under the repository's MIT License.
