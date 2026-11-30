#!/usr/bin/env python3

import argparse
import json
import re
from pathlib import Path

import anthropic

MODEL = "claude-sonnet-5-5"  

FORMAT_LINE = (
    "Follow the instructions inside the JSON document. "
    "End your answer with one final line in exactly this form: ROOT_CAUSE: <service name>"
)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("context_file", type=Path, help="one incident-context JSON file")
    parser.add_argument("--model", default=MODEL)
    args = parser.parse_args()

    raw = args.context_file.read_text(encoding="utf-8")
    json.loads(raw)  # fail early if the file is not valid JSON

    client = anthropic.Anthropic(timeout=900)
    response = client.messages.create(
        model=args.model,
        max_tokens=4000,
        messages=[{"role": "user", "content": f"{raw}\n\n{FORMAT_LINE}"}],
    )

    text = "".join(block.text for block in response.content if block.type == "text")
    match = re.search(r"ROOT_CAUSE:\s*(.+)", text)

    print(f"File:          {args.context_file.name}")
    print(f"Model:         {response.model}")
    print(f"Input tokens:  {response.usage.input_tokens:,}")
    print(f"Output tokens: {response.usage.output_tokens:,}")
    print(f"Root cause:    {match.group(1).strip() if match else 'not found, full answer below'}")
    if not match:
        print(text)
    print("\n--- Full answer ---\n" + text)

if __name__ == "__main__":
    main()