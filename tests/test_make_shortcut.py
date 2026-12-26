import plistlib
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import make_shortcut as m  # noqa: E402


def token_strings(node):
    """Yield every WFTextTokenString payload found anywhere in the structure."""
    if isinstance(node, dict):
        if node.get("WFSerializationType") == "WFTextTokenString":
            yield node["Value"]
        for v in node.values():
            yield from token_strings(v)
    elif isinstance(node, list):
        for v in node:
            yield from token_strings(v)


class Shortcut(unittest.TestCase):
    def setUp(self):
        self.wf = plistlib.loads(plistlib.dumps(m.build("owner/Repo"), fmt=plistlib.FMT_BINARY))

    def test_no_secret_and_import_question_targets_text_action(self):
        self.assertEqual(self.wf["WFWorkflowActions"][0]["WFWorkflowActionParameters"]["WFTextActionText"], "")
        q = self.wf["WFWorkflowImportQuestions"][0]
        self.assertEqual((q["ActionIndex"], q["ParameterKey"]), (0, "WFTextActionText"))
        self.assertNotIn("github_pat", repr(self.wf))

    def test_attachment_ranges_point_at_placeholder_char(self):
        found = 0
        for tok in token_strings(self.wf):
            for rng in tok["attachmentsByRange"]:
                start, length = map(int, re.findall(r"\d+", rng))
                self.assertEqual(tok["string"][start:start + length], m.OBJ, tok)
                found += 1
        self.assertEqual(found, 4)  # token, shared link, note, issue number

    def test_variable_references_resolve_to_earlier_actions(self):
        uuids = [a["WFWorkflowActionParameters"]["UUID"] for a in self.wf["WFWorkflowActions"]]
        for i, a in enumerate(self.wf["WFWorkflowActions"]):
            for tok in token_strings(a["WFWorkflowActionParameters"]):
                for att in tok["attachmentsByRange"].values():
                    if "OutputUUID" in att:
                        self.assertLess(uuids.index(att["OutputUUID"]), i)

    def test_asks_for_a_note_and_sends_it_as_issue_body(self):
        ask, post = (self.wf["WFWorkflowActions"][i] for i in (1, 2))
        self.assertEqual(ask["WFWorkflowActionIdentifier"], "is.workflow.actions.ask")
        body = [i for i in post["WFWorkflowActionParameters"]["WFJSONValues"]["Value"]
                ["WFDictionaryFieldValueItems"] if i["WFKey"]["Value"]["string"] == "body"][0]
        ref = body["WFValue"]["Value"]["attachmentsByRange"]["{0, 1}"]
        self.assertEqual(ref["OutputUUID"], ask["WFWorkflowActionParameters"]["UUID"])

    def test_posts_to_issues_api_with_pending_label(self):
        p = self.wf["WFWorkflowActions"][2]["WFWorkflowActionParameters"]
        self.assertEqual(p["WFURL"], "https://api.github.com/repos/owner/Repo/issues")
        self.assertEqual(p["WFHTTPMethod"], "POST")
        labels = [i for i in p["WFJSONValues"]["Value"]["WFDictionaryFieldValueItems"]
                  if i["WFKey"]["Value"]["string"] == "labels"][0]
        self.assertEqual(labels["WFValue"]["Value"][0]["WFValue"]["Value"]["string"], "pending")


class Slug(unittest.TestCase):
    def test_explicit_and_missing(self):
        self.assertEqual(m.library_slug("me/lib", Path("/nonexistent")), "me/lib")
        with self.assertRaises(SystemExit):
            m.library_slug(None, Path("/nonexistent"))
        with self.assertRaises(SystemExit):
            m.library_slug("not a slug", Path("/nonexistent"))


if __name__ == "__main__":
    unittest.main()
