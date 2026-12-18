"""Export provider API keys to UTF-8 TXT files, one key per line (no network)."""
import argparse
import json
from pathlib import Path
import re


def collect_keys(data):
    if not isinstance(data, dict) or not isinstance(data.get("providerConnections"), list):
        raise ValueError("Backup must contain a providerConnections list.")
    nodes = data.get("providerNodes", [])
    if not isinstance(nodes, list) or any(not isinstance(n, dict) for n in nodes):
        raise ValueError("providerNodes must be a list of objects.")
    names = {}
    for node in nodes:
        if isinstance(node.get("id"), str) and isinstance(node.get("name"), str):
            names[node["id"]] = node["name"]
    groups = {}
    skipped = 0
    for connection in data["providerConnections"]:
        if not isinstance(connection, dict):
            raise ValueError("Each provider connection must be an object.")
        if connection.get("authType") == "oauth":
            skipped += 1
            continue
        key = connection.get("apiKey")
        if key is None or key == "":
            skipped += 1
            continue
        provider = connection.get("provider")
        if not isinstance(provider, str) or not provider.strip():
            raise ValueError("A connection with an API key has no valid provider ID.")
        if not isinstance(key, str) or not key.strip() or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in key):
            raise ValueError("An API key is invalid or contains whitespace/control characters; nothing exported.")
        groups.setdefault(provider, {})[key] = None
    if not groups:
        raise ValueError("No provider API keys found (OAuth tokens are not exported).")
    return groups, names, skipped


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("backup", type=Path, help="9router backup JSON file")
    parser.add_argument("-o", "--output", type=Path, help="Output directory (adds -2, -3, ... if occupied)")
    args = parser.parse_args()
    try:
        with args.backup.open(encoding="utf-8-sig") as source:
            data = json.load(source)
        groups, names, skipped = collect_keys(data)
    except (OSError, UnicodeError, json.JSONDecodeError, RecursionError):
        parser.exit(1, "Error: cannot read backup as UTF-8 JSON. No credentials printed.\n")
    except ValueError as error:
        parser.exit(1, f"Error: {error}\n")

    requested = args.output or args.backup.with_name(args.backup.stem + "-keys")
    output = requested
    suffix = 2
    while True:
        try:
            output.mkdir(mode=0o700, parents=True, exist_ok=False)
            break
        except FileExistsError:
            output = requested.with_name(f"{requested.name}-{suffix}")
            suffix += 1
        except OSError:
            parser.exit(1, "Error: cannot create output directory.\n")
    print(f"Output directory: {output.resolve()}")
    try:
        for index, (provider, keys) in enumerate(groups.items(), 1):
            label = re.sub(r"[^\w-]+", "_", names.get(provider, provider))[:80].strip("_") or "provider"
            filename = output / f"{index:03d}_{label}.txt"
            with filename.open("x", encoding="utf-8", newline="\n") as target:
                target.write("\n".join(keys) + "\n")
    except OSError:
        parser.exit(1, "Error: export incomplete; output directory may contain plaintext keys.\n")
    count = sum(len(keys) for keys in groups.values())
    print(f"Exported {count} unique keys across {len(groups)} provider TXT files; skipped {skipped} connections.")
    print("Includes inactive connections; duplicates removed within each provider only.")
    print("WARNING: TXT files contain plaintext secrets. Do not share, commit, or cloud-sync them.")


if __name__ == "__main__":
    main()
