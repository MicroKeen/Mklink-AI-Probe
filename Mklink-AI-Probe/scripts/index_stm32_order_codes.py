"""Export STM32CubeMX db/mcu/families.xml model names, without register data."""
import argparse
from collections import defaultdict
from hashlib import sha256
import json
from pathlib import Path
import xml.etree.ElementTree as ET


def export(source, output):
    data = source.read_bytes()
    models = defaultdict(set)
    for entry in ET.fromstring(data).iter("Mcu"):
        model, pattern = entry.get("RPN", ""), entry.get("RefName", "")
        if model.startswith("STM32") and pattern:
            models[model].add(pattern)
    if not models:
        raise ValueError("No STM32 order codes in the supplied MCU database")
    # One row per reference part number keeps future catalog diffs readable.
    rows = [json.dumps(model) + ": " + json.dumps(sorted(patterns))
            for model, patterns in sorted(models.items())]
    output.write_text(
        '{\n  "source": "STM32CubeMX db/mcu/families.xml",\n  "sha256": "'
        + sha256(data).hexdigest() + '",\n  "models": {\n    '
        + ',\n    '.join(rows) + '\n  }\n}\n', encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("families", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    export(args.families, args.output)
