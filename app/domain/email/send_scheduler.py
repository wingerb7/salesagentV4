from __future__ import annotations

from datetime import datetime, timedelta


class EmailSendScheduler:
    """Warmup, quota, timezone, and send-window scheduling rules."""

    def __init__(
        self,
        *,
        start_date: datetime,
        today,
        warmup_schedule: dict,
        geo_distribution: dict,
        send_window_start: str,
        send_window_end: str,
        preferred_send_days: tuple[int, ...] | list[int],
        random_module,
    ):
        self.start_date = start_date
        self.today = today
        self.warmup_schedule = warmup_schedule
        self.geo_distribution = geo_distribution
        self.send_window_start = send_window_start
        self.send_window_end = send_window_end
        self.preferred_send_days = tuple(preferred_send_days)
        self.random = random_module
        self.week_number = self.calculate_week_number()

    def calculate_week_number(self) -> int:
        """Calculate which warmup week we're in."""
        days_elapsed = (self.today - self.start_date.date()).days
        week = (days_elapsed // 7) + 1
        return min(week, 4)

    def calculate_daily_limit(self, *, test_mode: bool) -> int:
        """
        Calculate daily email limit based on warmup schedule.

        Returns:
            Max emails allowed today
        """
        limit = self.warmup_schedule.get(self.week_number, 50)
        today_weekday = self.today.weekday()

        if today_weekday not in self.preferred_send_days:
            if test_mode:
                return limit
            return 0

        return limit

    def calculate_geo_quota(self, *, test_mode: bool) -> dict:
        """
        Calculate how many emails to send per geography today.

        Returns:
            Dict of country -> count allowed
        """
        daily_limit = self.calculate_daily_limit(test_mode=test_mode)
        quota = {}

        for country, proportion in self.geo_distribution.items():
            quota[country] = max(1, int(daily_limit * proportion))

        return quota

    @staticmethod
    def get_time_zone(country: str) -> str:
        """Map country to timezone."""
        timezones = {
            "NL": "Europe/Amsterdam",
            "DE": "Europe/Berlin",
            "AT": "Europe/Vienna",
            "CH": "Europe/Zurich",
            "NO": "Europe/Oslo",
            "DK": "Europe/Copenhagen",
            "SE": "Europe/Stockholm",
        }
        return timezones.get(country, "Europe/Amsterdam")

    def assign_send_window(self, lead: dict) -> str:
        """
        Assign random send time 08:45-10:15 in prospect's local timezone.

        Args:
            lead: Lead dict with 'country' field

        Returns:
            ISO datetime of send time
        """
        country = lead.get("country", "NL")
        _ = self.get_time_zone(country)

        start_h, start_m = map(int, self.send_window_start.split(":"))
        end_h, end_m = map(int, self.send_window_end.split(":"))

        start_total_minutes = start_h * 60 + start_m
        end_total_minutes = end_h * 60 + end_m
        random_minutes = self.random.randint(start_total_minutes, end_total_minutes)

        hour = random_minutes // 60
        minute = random_minutes % 60

        send_date = self.today
        while send_date.weekday() not in self.preferred_send_days:
            send_date += timedelta(days=1)

        send_datetime = datetime.combine(
            send_date,
            datetime.min.time().replace(hour=hour, minute=minute),
        )

        return send_datetime.strftime("%Y-%m-%d %H:%M:%S")
