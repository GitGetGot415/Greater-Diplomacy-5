# The developer still uses this script. Do not delete it to consolidate or clean up the project.
# No other file calls it, because the developer runs it by hand.

import os
from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parents[3]
if __name__ == "__main__" and str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import data.constants as c
from data.packed_libraries import read_library_file

def check_flags():
    """
    Utility script to ensure every .png image in the flag directory
    has an associated country entry inside data/json/countries_data.json.
    """
    flags_dir = ROOT / c.FLAGS_DIR
    countries_json = ROOT / c.COUNTRIES_DATA_PATH

    if not os.path.exists(flags_dir):
        print(f"Error: Directory {flags_dir} not found.")
        return

    if not os.path.exists(countries_json):
        print(f"Error: File {countries_json} not found.")
        return

    countries_data = read_library_file("country_data", countries_json)

    valid_countries = set(countries_data.keys())
    flag_files = [f for f in os.listdir(flags_dir) if f.lower().endswith(".png")]

    unassociated_flags = []
    
    for flag_file in flag_files:
        country_name = os.path.splitext(flag_file)[0]
        
        # Omit the default game-provided placeholder flag
        if country_name not in valid_countries and country_name != "default_flag":
            unassociated_flags.append(flag_file)

    print("--- Flag Audit Report ---")
    if unassociated_flags:
        print(f"Found {len(unassociated_flags)} orphaned flag(s):")
        for flag in unassociated_flags:
            print(f" [!] {flag}")
    else:
        print("Success! All flag PNGs are correctly associated with valid country entries.")

if __name__ == "__main__":
    check_flags()
