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
