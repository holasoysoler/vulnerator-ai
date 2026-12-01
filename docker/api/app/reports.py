"""SARIF 2.1.0 and Markdown export of the recorded findings."""

from __future__ import annotations

from typing import Any

SEVERITY_ORDER = ("critical", "high", "medium", "low", "info")
LEVEL = {
    "critical": "error",
    "high": "error",
    "medium": "warning",
    "low": "note",
    "info": "note",
}
GENERAL_RULE = {
    "id": "GENERAL",
    "name": "GENERAL",
    "shortDescription": {"text": "General finding (no ATT&CK technique)"},
}


def render_sarif(findings: list[dict[str, Any]]) -> dict[str, Any]:
    rules: dict[str, dict[str, Any]] = {}
    results: list[dict[str, Any]] = []

    for finding in findings:
        techniques = [str(technique) for technique in (finding.get("technique_ids") or [])]
        for technique in techniques:
            rules.setdefault(
                technique,
                {
                    "id": technique,
                    "name": technique,
                    "shortDescription": {"text": f"ATT&CK {technique}"},
                },
            )
        if not techniques:
            rules.setdefault("GENERAL", GENERAL_RULE)

        message = finding["title"]
        if finding.get("description"):
            message = f"{message}\n\n{finding['description']}"

        results.append(
            {
                "ruleId": techniques[0] if techniques else "GENERAL",
                "level": LEVEL.get(finding["severity"], "note"),
                "message": {"text": message},
                "properties": {"findingId": finding["id"], "status": finding["status"]},
            }
        )

    return {
        "version": "2.1.0",
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": "vulnerator-ai",
                        "version": "0.1.0",
                        "rules": [rules[key] for key in sorted(rules)],
                    }
                },
                "results": results,
            }
        ],
    }


def _cell(value: Any) -> str:
    return str(value if value is not None else "").replace("|", "\\|").replace("\n", " ")


def render_markdown(findings: list[dict[str, Any]]) -> str:
    lines: list[str] = ["# Vulnerator findings", ""]

    for severity in SEVERITY_ORDER:
        group = [finding for finding in findings if finding["severity"] == severity]
        if not group:
            continue
        lines += [
            f"## {severity.capitalize()}",
            "",
            "| id | title | status | techniques | asset |",
            "| --- | --- | --- | --- | --- |",
        ]
        for finding in group:
            techniques = ", ".join(finding.get("technique_ids") or [])
            lines.append(
                "| "
                + " | ".join(
                    [
                        _cell(finding["id"]),
                        _cell(finding["title"]),
                        _cell(finding["status"]),
                        _cell(techniques),
                        _cell(finding.get("asset")),
                    ]
                )
                + " |"
            )
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"
