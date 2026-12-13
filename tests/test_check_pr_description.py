"""scripts/check_pr_description: the questions of the pull request template must be answered"""

import os
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from typing import Any
from unittest import TestCase

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_check() -> Any:
    path = os.path.join(ROOT, "scripts", "check_pr_description")
    loader = SourceFileLoader("check_pr_description", path)
    spec = spec_from_loader("check_pr_description", loader)
    assert spec is not None
    module = module_from_spec(spec)
    loader.exec_module(module)
    return module


check = load_check()

with open(os.path.join(ROOT, ".github", "pull_request_template.md"), encoding="utf-8") as file:
    TEMPLATE = file.read()

ALL = [
    "Tested against a real iCloud account?",
    "Touches downloading, deleting or --prune-orphans?",
    "AI tool used?",
]


def answer(body: str, question: str, text: str) -> str:
    """The template with text after the question's closing ?**"""
    start = body.index(question)
    end = body.index("?**", start) + 3
    return body[:end] + " " + text + body[end:]


class CheckPrDescriptionTestCase(TestCase):
    def test_unanswered_template(self) -> None:
        self.assertEqual(ALL, check.missing_answers(TEMPLATE))

    def test_answered_template(self) -> None:
        body = answer(TEMPLATE, "Tested against a real iCloud account?", "yes, on 96 Live Photos")
        body = answer(body, "Touches downloading, deleting", "no")
        body = answer(body, "AI tool used?", "Claude Code, reviewed and tested by me")
        self.assertEqual([], check.missing_answers(body))

    def test_only_the_comments_count_as_unanswered(self) -> None:
        body = answer(TEMPLATE, "AI tool used?", "no")
        self.assertEqual(ALL[:2], check.missing_answers(body))

    def test_comment_without_its_end_is_not_an_answer(self) -> None:
        body = TEMPLATE.replace("please make sure you understand the change. -->", "")
        self.assertIn("**AI tool used?** <!-- no, or which tool", body)
        self.assertEqual(ALL, check.missing_answers(body))

    def test_answer_before_a_comment_without_its_end(self) -> None:
        body = answer(TEMPLATE, "AI tool used?", "no")
        body = body.replace("please make sure you understand the change. -->", "")
        self.assertEqual(ALL[:2], check.missing_answers(body))

    def test_answer_on_the_next_line(self) -> None:
        body = "\n".join(
            [
                "**Tested against a real iCloud account?**",
                "No, only the tests.",
                "**Touches downloading, deleting or `--prune-orphans`?**",
                "",
                "yes",
                "**AI tool used?**",
                "no",
            ]
        )
        self.assertEqual([], check.missing_answers(body))

    def test_next_line_that_is_not_an_answer(self) -> None:
        body = "\n".join(
            [
                "**Tested against a real iCloud account?**",
                "- [ ] Tests added",
                "**Touches downloading, deleting?** no",
                "**AI tool used?**",
                "## Checklist",
            ]
        )
        self.assertEqual([ALL[0], ALL[2]], check.missing_answers(body))

    def test_description_without_the_template(self) -> None:
        self.assertEqual(ALL, check.missing_answers("Fixes #1511\n\nSome description."))
        self.assertEqual(ALL, check.missing_answers(""))

    def test_answers_in_plain_text(self) -> None:
        """Without the bold and with slightly different wording, as on #1539"""
        for body in (
            "Tested against a real iCloud account? No, it needs a damaged photo.\n"
            "Touches downloading/deleting? Indirectly, no delete logic changes.\n"
            "AI tool used? Muse assisted; I reviewed the change.",
            "- Tested on a real iCloud account: yes, see the log below\n"
            "- __Touches downloading or deleting?__ no\n"
            "- ai tools used: none",
        ):
            with self.subTest(body=body):
                self.assertEqual([], check.missing_answers(body))

    def test_real_account_with_only_a_yes_or_no(self) -> None:
        rest = "\n\n**Touches downloading?** no\n**AI tool used?** no"
        for text in ("no", "No.", "Yes", "yes!", "Not tested.", "\nNo", "No.\n\n## Checklist"):
            with self.subTest(text=text):
                body = f"**Tested against a real iCloud account?** {text}{rest}"
                self.assertEqual([check.NEEDS_DETAILS], check.missing_answers(body))

    def test_real_account_with_details(self) -> None:
        rest = "\n\n**Touches downloading?** no\n**AI tool used?** no"
        for text in (
            "Not applicable",
            "n/a, documentation only",
            "No: the error can't be triggered. A normal run works.",
            "Yes\n\n```\nicloudpd --recent 1\nDownloaded IMG_1.JPG\n```",
            "\nYes:\n- before: IMG_1.JPG",
        ):
            with self.subTest(text=text):
                body = f"**Tested against a real iCloud account?** {text}{rest}"
                self.assertEqual([], check.missing_answers(body))

    def test_unanswered_in_plain_text(self) -> None:
        body = "Tested against a real iCloud account?\nTouches downloading?\n\nAI tool used?"
        self.assertEqual(ALL, check.missing_answers(body))

    def test_mention_in_a_sentence_is_not_an_answer(self) -> None:
        body = "I tested against a real iCloud account: fine. This touches downloading: yes."
        self.assertEqual(ALL, check.missing_answers(body))
