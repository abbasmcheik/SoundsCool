#!/usr/bin/env python3
"""Generate the iPhone "Save Reel" Shortcut file (no secrets inside).

The shortcut appears in the share sheet for links. It POSTs a new issue
(title = the shared link, body = an optional note you type, label `pending`) to
the GitHub repo. On import the
iPhone asks once for your GitHub token; the token never lives in this repo.

    python3 scripts/make_shortcut.py [--library OWNER/NAME] [--out DIR] [--icloud]

Output: "Save Reel.shortcut" (signed with `shortcuts sign`, so iOS accepts it).
--icloud also copies it to iCloud Drive/SoundsCool so it shows up in the
Files app on the phone.
"""
from __future__ import annotations

import argparse
import plistlib
import re
import shutil
import subprocess
import sys
import time
import tomllib
import uuid
from pathlib import Path

OBJ = "￼"  # placeholder char where a variable is inserted in a string
NAME = "Save Reel"


def token_string(text: str, attachments: dict | None = None) -> dict:
    return {"Value": {"string": text, "attachmentsByRange": attachments or {}},
            "WFSerializationType": "WFTextTokenString"}


def text_item(key: str, value: dict) -> dict:
    return {"WFItemType": 0, "WFKey": token_string(key), "WFValue": value}


def dictionary(items: list[dict]) -> dict:
    return {"Value": {"WFDictionaryFieldValueItems": items},
            "WFSerializationType": "WFDictionaryFieldValue"}


def build(slug: str) -> dict:
    u_token, u_ask, u_post, u_number, u_note = (str(uuid.uuid4()).upper() for _ in range(5))

    bearer = "Bearer " + OBJ
    headers = dictionary([
        text_item("Authorization", token_string(bearer, {
            f"{{{len(bearer) - 1}, 1}}": {"OutputUUID": u_token, "Type": "ActionOutput",
                                           "OutputName": "Text"}})),
        text_item("Accept", token_string("application/vnd.github+json")),
        text_item("X-GitHub-Api-Version", token_string("2022-11-28")),
    ])
    body = dictionary([
        text_item("title", token_string(OBJ, {"{0, 1}": {"Type": "ExtensionInput"}})),
        text_item("body", token_string(OBJ, {"{0, 1}": {
            "OutputUUID": u_ask, "Type": "ActionOutput", "OutputName": "Provided Input"}})),
        {"WFItemType": 2, "WFKey": token_string("labels"),
         "WFValue": {"Value": [{"WFItemType": 0, "WFValue": token_string("pending")}],
                     "WFSerializationType": "WFArrayParameterState"}},
    ])
    note_text = "SoundsCool issue #" + OBJ

    actions = [
        {   # 0: holds the token; the import question fills it in
            "WFWorkflowActionIdentifier": "is.workflow.actions.gettext",
            "WFWorkflowActionParameters": {"WFTextActionText": "", "UUID": u_token},
        },
        {   # 1: optional instructions for Claude; may be left empty
            "WFWorkflowActionIdentifier": "is.workflow.actions.ask",
            "WFWorkflowActionParameters": {
                "WFAskActionPrompt": "Note for Claude (optional)",
                "WFInputType": "Text",
                "WFAllowsMultilineText": True,
                "UUID": u_ask,
            },
        },
        {   # 2: create the issue
            "WFWorkflowActionIdentifier": "is.workflow.actions.downloadurl",
            "WFWorkflowActionParameters": {
                "WFURL": f"https://api.github.com/repos/{slug}/issues",
                "WFHTTPMethod": "POST",
                "WFHTTPBodyType": "JSON",
                "WFHTTPHeaders": headers,
                "WFJSONValues": body,
                "ShowHeaders": True,
                "UUID": u_post,
            },
        },
        {   # 3: pull the issue number out of GitHub's reply
            "WFWorkflowActionIdentifier": "is.workflow.actions.getvalueforkey",
            "WFWorkflowActionParameters": {
                "WFDictionaryKey": "number",
                "WFGetDictionaryValueType": "Value",
                "WFInput": {"Value": {"OutputUUID": u_post, "Type": "ActionOutput",
                                      "OutputName": "Contents of URL"},
                            "WFSerializationType": "WFTextTokenAttachment"},
                "UUID": u_number,
            },
        },
        {   # 4: confirm on screen (empty number = it failed)
            "WFWorkflowActionIdentifier": "is.workflow.actions.notification",
            "WFWorkflowActionParameters": {
                "WFNotificationActionTitle": "Reel queued",
                "WFNotificationActionBody": token_string(note_text, {
                    f"{{{len(note_text) - 1}, 1}}": {"OutputUUID": u_number, "Type": "ActionOutput",
                                                      "OutputName": "Dictionary Value"}}),
                "UUID": u_note,
            },
        },
    ]
    return {
        "WFWorkflowClientVersion": "2700",
        "WFWorkflowMinimumClientVersion": 900,
        "WFWorkflowMinimumClientVersionString": "900",
        "WFWorkflowIcon": {"WFWorkflowIconStartColor": 4282601983,
                           "WFWorkflowIconGlyphNumber": 59511},
        "WFWorkflowTypes": ["ActionExtension"],  # show in the share sheet
        "WFWorkflowInputContentItemClasses": ["WFURLContentItem", "WFStringContentItem"],
        "WFWorkflowHasShortcutInputVariables": True,
        "WFWorkflowImportQuestions": [{
            "ParameterKey": "WFTextActionText",
            "Category": "Parameter",
            "ActionIndex": 0,
            "Text": "Paste your GitHub token (the one with Issues access to SoundsCool)",
            "DefaultValue": "",
        }],
        "WFWorkflowActions": actions,
    }


def library_slug(arg: str | None, repo: Path) -> str:
    """owner/name of the PRIVATE library repo: --library, else pipeline/config.toml."""
    slug = arg
    cfg = repo / "pipeline" / "config.toml"
    if not slug and cfg.exists():
        slug = tomllib.loads(cfg.read_text()).get("library_repo", "")
    if not slug or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", slug):
        sys.exit('pass --library owner/name, or set library_repo = "owner/name" in pipeline/config.toml')
    return slug


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--library", metavar="OWNER/NAME",
                    help="your PRIVATE library repo (default: library_repo in pipeline/config.toml)")
    ap.add_argument("--out", type=Path, default=Path.home() / ".cache/soundscool/shortcut")
    ap.add_argument("--icloud", action="store_true",
                    help="also copy to iCloud Drive/SoundsCool (visible in Files on the iPhone)")
    args = ap.parse_args()
    repo = Path(__file__).resolve().parent.parent
    args.out.mkdir(parents=True, exist_ok=True)

    raw = args.out / f"{NAME}.unsigned.shortcut"
    signed = args.out / f"{NAME}.shortcut"
    raw.write_bytes(plistlib.dumps(build(library_slug(args.library, repo)), fmt=plistlib.FMT_BINARY))
    for attempt in range(1, 5):  # Apple's signing service errors out now and then
        p = subprocess.run(["shortcuts", "sign", "--mode", "anyone", "--input", str(raw),
                            "--output", str(signed)], capture_output=True, text=True)
        if p.returncode == 0 and signed.exists():
            break
        print(f"signing attempt {attempt} failed: {(p.stderr or p.stdout).strip()[:100]}", file=sys.stderr)
        time.sleep(3)
    else:
        sys.exit("could not sign the shortcut (needs internet and iCloud sign-in)")
    raw.unlink()
    print(f"created {signed}")

    if args.icloud:
        dest = Path.home() / "Library/Mobile Documents/com~apple~CloudDocs/SoundsCool"
        dest.mkdir(parents=True, exist_ok=True)
        shutil.copy2(signed, dest / signed.name)
        print(f"copied to iCloud Drive/SoundsCool/{signed.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
