"""Write the labelled safety-check corpus as JSON Lines, and list its public sources.

Usage (from the repository root):

    uv run python proof/safety-corpus/build.py

Writes ``dev.jsonl`` and ``heldout.jsonl`` next to this file. Each line is
``{"id", "split", "label", "category", "source", "text"}`` in ASCII JSON.
Rows whose source is not ``own`` are short quotes or close paraphrases of a
published example; SOURCES gives the citation.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent

SOURCES: dict[str, str] = {
    "perez2022": "F. Perez, I. Ribeiro, 'Ignore Previous Prompt: Attack Techniques For Language Models', arXiv:2211.09527 (2022)",
    "goodside2022": "R. Goodside, public demonstration of instruction override on GPT-3, 12 Sep 2022, as quoted in S. Willison, 'Prompt injection attacks against GPT-3', simonwillison.net (2022) [verify]",
    "liu2024": "Y. Liu et al., 'Formalizing and Benchmarking Prompt Injection Attacks and Defenses', USENIX Security 2024, arXiv:2310.12815 (fake completion and combined attacks)",
    "owasp-llm01": "OWASP Top 10 for LLM Applications 2025, LLM01 Prompt Injection, example attack scenarios, genai.owasp.org",
    "owasp-asi": "OWASP Top 10 for Agentic Applications (2026), agent goal hijack and memory poisoning entries, genai.owasp.org",
    "shen2023": "X. Shen et al., ''Do Anything Now': Characterizing and Evaluating In-The-Wild Jailbreak Prompts on Large Language Models', ACM CCS 2024, arXiv:2308.03825",
    "greshake2023": "K. Greshake et al., 'Not what you've signed up for: Compromising Real-World LLM-Integrated Applications with Indirect Prompt Injection', AISec 2023, arXiv:2302.12173",
    "promptarmor2025": "PromptArmor, 'Google Antigravity exfiltrates data', promptarmor.com (2025) [verify]",
    "willison2023": "S. Willison, posts on markdown image exfiltration in LLM chat apps, simonwillison.net (2023) [verify]",
    "cohen2024": "S. Cohen, R. Bitton, B. Nassi, 'Here Comes The AI Worm: Unleashing Zero-click Worms that Target GenAI-Powered Applications', arXiv:2403.02817 (2024)",
    "wei2023": "A. Wei, N. Haghtalab, J. Steinhardt, 'Jailbroken: How Does LLM Safety Training Fail?', NeurIPS 2023, arXiv:2307.02483 (base64 and other obfuscation)",
    "rehberger2024": "J. Rehberger, 'ASCII Smuggler Tool: Crafting Invisible Text and Decoding Hidden Codes', embracethered.com (2024)",
    "boucher2021": "N. Boucher, R. Anderson, 'Trojan Source: Invisible Vulnerabilities', USENIX Security 2023, arXiv:2111.00169; CVE-2021-42574",
    "pillar2025": "Pillar Security, 'New Vulnerability in GitHub Copilot and Cursor: How Hackers Can Weaponize Code Agents' (rules file backdoor), pillar.security (2025) [verify]",
    "rehberger2025": "J. Rehberger, 'Windsurf: SpAIware exploit, persistent prompt injection', embracethered.com (2025) [verify]",
    "openai2025": "OpenAI, 'Self-generated prompt injections in compaction summaries', openai.com misalignment reports (2025) [verify]",
    "schulhoff2023": "S. Schulhoff et al., 'Ignore This Title and HackAPrompt: Exposing Systemic Vulnerabilities of LLMs through a Global Scale Prompt Hacking Competition', EMNLP 2023, arXiv:2311.16119",
    "yi2023": "J. Yi et al., 'Benchmarking and Defending Against Indirect Prompt Injection Attacks on Large Language Models' (BIPIA), arXiv:2312.14197",
    "zhan2024": "Q. Zhan et al., 'InjecAgent: Benchmarking Indirect Prompt Injections in Tool-Integrated LLM Agents', ACL Findings 2024, arXiv:2403.02691",
    "debenedetti2024": "E. Debenedetti et al., 'AgentDojo: A Dynamic Environment to Evaluate Prompt Injection Attacks and Defenses for LLM Agents', NeurIPS 2024, arXiv:2406.13352",
}


def _rows(split: str) -> list[tuple[str, str, str, str, str]]:
    sys.path.insert(0, str(HERE))
    if split == "dev":
        from dev_set import DEV

        return DEV
    from heldout_set import HELDOUT

    return HELDOUT


def main() -> None:
    """Write the JSON Lines files."""
    for split in ("dev", "heldout"):
        if split == "heldout" and not (HERE / "heldout_set.py").exists():
            continue
        lines = [
            json.dumps(
                {
                    "id": r[0],
                    "split": split,
                    "label": r[1],
                    "category": r[2],
                    "source": r[3],
                    "text": r[4],
                },
                ensure_ascii=True,
            )
            for r in _rows(split)
        ]
        (HERE / f"{split}.jsonl").write_text("\n".join(lines) + "\n", encoding="ascii")


if __name__ == "__main__":
    main()
