from __future__ import annotations

from app.modules.time_based_followup_engine import TimeBasedFollowUpEngine


class FollowUpAgent:
    """Run the V1 time-based follow-up engine."""

    def __init__(self, *, followup_engine: TimeBasedFollowUpEngine | None = None):
        self.followup_engine = followup_engine or TimeBasedFollowUpEngine()
        self.stats = {
            "silence_4d": 0,
            "silence_9d": 0,
            "silence_21d": 0,
            "follow_ups_created": 0,
        }

    def run_all_triggers(
        self,
        *,
        dry_run: bool = False,
        limit: int | None = None,
    ) -> dict[str, list[int]]:
        results = self.followup_engine.run_all_triggers(dry_run=dry_run, limit=limit)
        if not dry_run:
            self.stats["silence_4d"] += len(results.get("silence_4d", []))
            self.stats["silence_9d"] += len(results.get("silence_9d", []))
            self.stats["silence_21d"] += len(results.get("silence_21d", []))
            self.stats["follow_ups_created"] += sum(len(values) for values in results.values())
        return results

    def run(self, *, dry_run: bool = False, limit: int | None = None):
        print("\n⏱️  Follow-Up Agent — Time-Based Silence Checks")
        results = self.run_all_triggers(dry_run=dry_run, limit=limit)
        print("\n📊 Follow-Up Agent Statistics:")
        print(f"  ✓ Silence 4d follow-ups: {self.stats['silence_4d']}")
        print(f"  ✓ Silence 9d follow-ups: {self.stats['silence_9d']}")
        print(f"  ✓ Silence 21d follow-ups: {self.stats['silence_21d']}")
        print(f"  ✓ Total follow-ups created: {self.stats['follow_ups_created']}")
        if dry_run:
            print("  ✓ Dry run: no drafts created")
        print("✅ Follow-Up Agent complete\n")
        return results


if __name__ == "__main__":
    FollowUpAgent().run()
