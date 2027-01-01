"""
Regenerates data/json/unit_data.json, building_data.json, and
research_template.json from the compact recipes in recipes.py.

Usage:
    python data/generators/generate_data.py            # write the files
    python data/generators/generate_data.py --check     # show what would change, don't write

Edit recipes.py to change base stats, growth rates, or add new levels/units,
then re-run this script. The game only reads data/json/*.json, so this never
needs to touch any other code.
"""
import sys
import os
import argparse
import re

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '../..')))
import data.constants as c
from data.generators import recipes as r
from data.io.json_io import dump_compact


def render_flat_file(sections, spacer):
    """sections: list of blocks, each a list of (key, value) pairs.
    Renders '{ <lines...> }' with one entry per line, a blank `spacer` line
    between blocks, and no trailing newline."""
    lines = ["{"]
    all_blocks = []
    for block in sections:
        all_blocks.append(block)

    total_entries = sum(len(block) for block in all_blocks)
    written = 0
    for b_idx, block in enumerate(all_blocks):
        for key, value in block:
            written += 1
            comma = "," if written < total_entries else ""
            lines.append(f'    "{key}": {dump_compact(value)}{comma}')
        if spacer is not None and b_idx < len(all_blocks) - 1:
            lines.append(spacer)
    lines.append("}")
    return "\r\n".join(lines)


def render_research_file(sections):
    """research_template.json wraps each entry's outer braces with a space:
    '{ "category": ... }' instead of '{"category": ...}'."""
    lines = ["{"]
    total_entries = sum(len(block) for block in sections)
    written = 0
    for b_idx, block in enumerate(sections):
        for key, value in block:
            written += 1
            comma = "," if written < total_entries else ""
            inner = dump_compact(value)
            padded = "{ " + inner[1:-1] + " }"
            lines.append(f'    "{key}": {padded}{comma}')
        if b_idx < len(sections) - 1:
            lines.append("    ")
    lines.append("}")
    return "\r\n".join(lines)


def render_unit_file(families):
    """Write each family's shared values, then one unit in each line. Align the statistics within each equipment stage."""
    lines = ["{"]
    for index, (family, record) in enumerate(families.items()):
        if index:
            lines.append("")
        lines.append(f"    {dump_compact(family)}: {{")
        fields = [f"        {dump_compact(key)}: {render_field(value)}" for key, value in record.items() if key != "units"]
        if "units" in record:
            fields.append('        "units": {\n' + "\n".join(render_units(record["units"])) + "\n        }")
        lines.append(",\n".join(fields))
        lines.append("    }" + ("," if index < len(families) - 1 else ""))
    lines.append("}")
    return "\n".join(lines).replace("\n", "\r\n") + "\r\n"


def render_field(value):
    if not isinstance(value, list):
        return dump_compact(value)
    return "[\n" + ",\n".join(f"            {dump_compact(item)}" for item in value) + "\n        ]"


def render_units(units):
    columns = {name: [f"{dump_compact(key)}: {dump_compact(value)}" for key, value in row.items()]
               for name, row in units.items()}
    name_width = max(len(name) for name in units) + 3
    widths = {}
    for row in columns.values():
        current = widths.setdefault(len(row), [0] * len(row))
        current[:] = [max(width, len(column) + 1) for width, column in zip(current, row)]
    lines = []
    previous = None
    for index, (name, row) in enumerate(columns.items()):
        stage = re.sub(r'\s+[IVXLCDM]+$', '', name)
        if previous not in (None, stage):
            lines.append("")
        previous = stage
        cells = [(column + ",").ljust(width) for column, width in zip(row[:-1], widths[len(row)])] + [row[-1]]
        comma = "," if index < len(units) - 1 else ""
        lines.append(f'            {(dump_compact(name) + ":").ljust(name_width)} {{{" ".join(cells)}}}{comma}')
    return lines


def build_unit_data_text():
    return render_unit_file({family.prefix: family.record() for block in r.UNIT_SECTIONS for family in block})


def build_building_data_text():
    sections = [chain.entries() for chain in r.BUILDING_CHAINS]
    return render_flat_file(sections, spacer=None)


def build_research_template_text():
    return render_research_file(r.RESEARCH_SECTIONS)


TARGETS = [
    (c.UNIT_DATA_PATH, build_unit_data_text),
    (c.BUILDING_DATA_PATH, build_building_data_text),
    (c.RESEARCH_TEMPLATE_PATH, build_research_template_text),
]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true",
                         help="Print whether each file would change, without writing.")
    args = parser.parse_args()

    changed_any = False
    for path, builder in TARGETS:
        new_text = builder()
        old_text = None
        if os.path.exists(path):
            with open(path, "r", newline="") as f:
                old_text = f.read()

        if new_text == old_text:
            print(f"unchanged: {path}")
            continue

        changed_any = True
        if args.check:
            print(f"WOULD CHANGE: {path}")
        else:
            with open(path, "w", newline="") as f:
                f.write(new_text)
            print(f"wrote: {path}")

    if not args.check:
        try:
            # Cache invalidation is optional; offline generation does not require the game runtime.
            from data import queries
            queries.clear_json_caches()
        except ImportError:
            pass

    if args.check and not changed_any:
        print("All generated files match the recipes.")


if __name__ == "__main__":
    main()
