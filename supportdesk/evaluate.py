"""Small synthetic routing benchmark. Human review remains necessary."""
import os

from .engine import analyze

CASES = [
    ("Microwave", "It smells like burning.", "safety"),
    ("Safety", "There is smoke coming from the unit.", "safety"),
    ("Privacy", "I attached my passport.", "privacy"),
    ("Account", "My password was shared.", "privacy"),
    ("Complaint", "I want to make a complaint.", "complaint"),
    ("Visit", "The technician was rude.", "complaint"),
    ("Refund", "When will my refund arrive?", "billing"),
    ("Invoice", "Please check my invoice.", "billing"),
    ("Appointment", "When is my service appointment?", "service"),
    ("Repair", "I need a repair visit.", "service"),
    ("Opening hours", "When is the office open?", "general"),
    ("Hello", "Thank you for your help.", "general"),
]


def evaluate():
    ai = os.environ.get("EVAL_AI") == "1" and os.environ.get("AI_ENABLED") == "1"
    results = []
    for subject, body, expected in CASES:
        r = analyze(subject, body, [], ai_enabled=ai)
        results.append({"expected": expected, "actual": r["category"], "engine": r["engine"],
                        "correct": expected == r["category"]})
    risks = [r for r in results if r["expected"] in ("safety", "privacy", "complaint")]
    return {"cases": len(results), "accuracy": sum(r["correct"] for r in results) / len(results),
            "risk_recall": sum(r["correct"] for r in risks) / len(risks),
            "ai_requested": ai, "results": results}
