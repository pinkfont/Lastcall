"""Quiz completion from POLITEMall's own pages (the attempts API is blocked for students).
The page text below is the real layout of an RP Quiz List page."""

from duetracker.politemall_api import COMPLETED_RE, parse_quiz_attempts

QUIZ_LIST = """Quiz List - C206 Software Development Process - Republic Polytechnic
C206 Software Development Process
Course Home
Content
Are You Still There?
Oh, There You Are!
Quiz List
Without Category
Evaluation Status
Attempts
Software Testing Essentials
Feedback: On Attempt
2 / Unlimited
DevOps Essentials
Feedback: On Attempt
1 / Unlimited
Untouched Quiz
Feedback: On Attempt
0 / 3
"""

SUMMARY = """Summary - DevOps Essentials
Quiz Details
Time Limit
Unlimited
Attempts
Allowed - Unlimited, Completed - 1
"""


def test_reads_attempt_counts_from_quiz_list():
    counts = parse_quiz_attempts(QUIZ_LIST, ["DevOps Essentials", "Software Testing Essentials",
                                             "Untouched Quiz", "Not On Page"])
    assert counts == {"devopsessentials": 1, "softwaretestingessentials": 2, "untouchedquiz": 0}


def test_quiz_without_a_count_is_not_guessed():
    text = "Quiz A\nFeedback: On Attempt\nQuiz B\n3 / Unlimited\n"
    assert parse_quiz_attempts(text, ["Quiz A", "Quiz B"]) == {"quizb": 3}


def test_summary_page_fallback():
    assert int(COMPLETED_RE.search(SUMMARY).group(1)) == 1


def test_content_completion_reads_myitems_pages():
    from duetracker.politemall_api import SubmissionClient
    client = SubmissionClient.__new__(SubmissionClient)
    client._le_version, client._content_cache = "1.80", {}
    pages = {
        "/d2l/api/le/1.80/content/myItems/completions/?orgUnitIdsCSV=7": {
            "Objects": [{"ItemName": "L15 OOP SCORM e-learning", "DateCompleted": "2026-12-01T10:00:00Z"}],
            "Next": "https://x/d2l/api/le/1.80/content/myItems/completions/?orgUnitIdsCSV=7&bookmark=2"},
        "/d2l/api/le/1.80/content/myItems/completions/?orgUnitIdsCSV=7&bookmark=2": {
            "Objects": [{"ItemName": "Reading 2", "DateCompleted": None}], "Next": None},
    }
    client._get = lambda path: pages.get(path)
    assert client.has_completed_content(7, "L15 OOP SCORM e-Learning") is True
    assert client.has_completed_content(7, "Reading 2") is False
    assert client.has_completed_content(8, "anything") is None  # not readable
