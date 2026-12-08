"""Check SciSim-Opt skill discovery metadata, local references, shared resources, and DrivAer + minimal source mappings."""
import re
import sys

from analysis_io import load_analysis
from sync_resources import ROOT, resource_pairs
from validate_analysis import validate


def main():
    try:
        import yaml
    except ImportError:
        raise SystemExit("Install format checker dependency: python -m pip install PyYAML")
    errors = []
    skills = sorted((ROOT / "skills").glob("*/SKILL.md"))
    for entry in skills:
        text = entry.read_text(encoding="utf-8")
        match = re.match(r"\A---\n(.*?)\n---\n", text, re.S)
        if not match:
            errors.append(f"Invalid frontmatter: {entry}")
            continue
        meta = yaml.safe_load(match.group(1))
        if not isinstance(meta, dict):
            errors.append(f"Frontmatter must be a mapping: {entry}")
            continue
        name = meta.get("name")
        if name != entry.parent.name or not isinstance(name, str) or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", name):
            errors.append(f"Invalid name: {entry}")
        if not meta.get("description") or not isinstance(name, str) or len(name) >= 64:
            errors.append(f"Invalid discovery metadata: {entry}")
        for link in re.findall(r"\]\(([^)]+)\)", text):
            target_link = link.split("#", 1)[0].strip()
            if target_link and "://" not in target_link and not (entry.parent / target_link).is_file():
                errors.append(f"Missing reference: {entry}: {link}")
        ui_path = entry.parent / "agents/openai.yaml"
        if not ui_path.is_file():
            errors.append(f"Missing UI metadata: {ui_path}")
            continue
        ui = yaml.safe_load(ui_path.read_text(encoding="utf-8"))
        interface = ui.get("interface") if isinstance(ui, dict) else None
        if not isinstance(interface, dict):
            errors.append(f"Invalid UI metadata structure: {ui_path}")
            continue
        short_desc = interface.get("short_description", "")
        default_prompt = interface.get("default_prompt", "")
        if not isinstance(short_desc, str) or not 20 <= len(short_desc) <= 64:
            errors.append(f"Invalid UI description: {entry}")
        if not isinstance(default_prompt, str) or f"${name}" not in default_prompt:
            errors.append(f"Missing skill in default prompt: {entry}")

    for source, target in resource_pairs():
        if not target.is_file() or source.read_bytes() != target.read_bytes():
            errors.append(f"Stale bundled resource: {target}")

    # Validate minimal self-test example
    minimal = ROOT / "example/minimal"
    if (minimal / "analysis.json").is_file():
        errors.extend(validate(load_analysis(minimal / "analysis.json"), minimal))

    # Validate built-in OpenFOAM DrivAer analysis.json against actual C++ submission source
    drivaer_analysis = ROOT / "analysis/analysis.json"
    drivaer_src = ROOT / "example/openfoam/simpleFoam-submission"
    if drivaer_analysis.is_file():
        errors.extend(validate(load_analysis(drivaer_analysis), drivaer_src))

    if errors:
        print("\n".join(errors), file=sys.stderr)
        return 1
    print(f"PASS: {len(skills)} skills, local references, synchronized resources, and DrivAer + minimal source mappings")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
