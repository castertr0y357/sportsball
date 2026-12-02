import datetime
from typing import List, Dict, Any, Tuple, Set
from django.utils import timezone
from django.db import transaction
from leagues.models import Season, Game, Team


WEEKDAY_MAP = {
    '0': 0, 'mon': 0, 'monday': 0,
    '1': 1, 'tue': 1, 'tuesday': 1,
    '2': 2, 'wed': 2, 'wednesday': 2,
    '3': 3, 'thu': 3, 'thursday': 3,
    '4': 4, 'fri': 4, 'friday': 4,
    '5': 5, 'sat': 5, 'saturday': 5,
    '6': 6, 'sun': 6, 'sunday': 6,
}


def _easter_sunday(year: int) -> datetime.date:
    """Anonymous Gregorian Easter computus."""
    a = year % 19
    b = year // 100
    c = year % 100
    d = b // 4
    e = b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i = c // 4
    k = c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31
    day = ((h + l - 7 * m + 114) % 31) + 1
    return datetime.date(year, month, day)


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> datetime.date:
    """Returns nth occurrence (1-indexed) of weekday (0=Mon..6=Sun) in month."""
    first = datetime.date(year, month, 1)
    offset = (weekday - first.weekday()) % 7
    return first + datetime.timedelta(days=offset + (n - 1) * 7)


def _last_weekday(year: int, month: int, weekday: int) -> datetime.date:
    if month == 12:
        nxt = datetime.date(year + 1, 1, 1)
    else:
        nxt = datetime.date(year, month + 1, 1)
    last_day = nxt - datetime.timedelta(days=1)
    offset = (last_day.weekday() - weekday) % 7
    return last_day - datetime.timedelta(days=offset)


def get_us_holidays_in_range(start_date: datetime.date, end_date: datetime.date) -> List[Dict[str, str]]:
    """Auto-detects common US & Christian holidays falling within [start_date, end_date]."""
    if end_date < start_date:
        return []
    candidates = []
    for yr in range(start_date.year, end_date.year + 1):
        easter = _easter_sunday(yr)
        thanksgiving = _nth_weekday(yr, 11, 3, 4)
        year_holidays = [
            (datetime.date(yr, 1, 1), "New Year's Day"),
            (_nth_weekday(yr, 1, 0, 3), "Martin Luther King Jr. Day"),
            (_nth_weekday(yr, 2, 0, 3), "Presidents' Day"),
            (easter - datetime.timedelta(days=2), "Good Friday"),
            (easter, "Easter Sunday"),
            (_last_weekday(yr, 5, 0), "Memorial Day"),
            (datetime.date(yr, 6, 19), "Juneteenth"),
            (datetime.date(yr, 7, 4), "Independence Day"),
            (_nth_weekday(yr, 9, 0, 1), "Labor Day"),
            (_nth_weekday(yr, 10, 0, 2), "Columbus Day / Indigenous Peoples' Day"),
            (datetime.date(yr, 11, 11), "Veterans Day"),
            (thanksgiving, "Thanksgiving Day"),
            (thanksgiving + datetime.timedelta(days=1), "Day After Thanksgiving"),
            (datetime.date(yr, 12, 24), "Christmas Eve"),
            (datetime.date(yr, 12, 25), "Christmas Day"),
            (datetime.date(yr, 12, 31), "New Year's Eve"),
        ]
        for dt, label in year_holidays:
            if start_date <= dt <= end_date:
                candidates.append({
                    'date': dt.strftime('%Y-%m-%d'),
                    'display': dt.strftime('%a, %b %d, %Y'),
                    'name': label,
                })
    candidates.sort(key=lambda h: h['date'])
    return candidates


def compute_buffer_pause_rounds(
    total_rounds: int,
    buffer_weeks_count: int,
    buffer_week_override: int | None = None,
) -> Tuple[Set[int], bool]:
    """
    Determines which regular-season round indices (1-based) are followed by a 1-week buffer break,
    and whether a trailing buffer week sits right before playoffs.
    - 0 buffer weeks -> no mid-season breaks, no trailing buffer.
    - 1 buffer week -> trailing before playoffs by default, or inserted after buffer_week_override if < total_rounds.
    - 2+ buffer weeks -> 1 trailing before playoffs + remaining (N-1) spaced evenly mid-season.
    """
    if buffer_weeks_count <= 0 or total_rounds <= 0:
        return set(), False

    if buffer_weeks_count == 1:
        if buffer_week_override and 1 <= buffer_week_override < total_rounds:
            return {buffer_week_override}, False
        return set(), True

    mid_breaks = buffer_weeks_count - 1
    pause_rounds = set()
    if total_rounds > 1:
        for k in range(1, mid_breaks + 1):
            r = round(k * total_rounds / (mid_breaks + 1))
            r = max(1, min(total_rounds - 1, r))
            pause_rounds.add(r)
    return pause_rounds, True


def parse_time_str(time_str: str) -> datetime.time:
    """Parse time string like '18:30', '6:30 PM', '09:00', '19:45'."""
    s = time_str.strip()
    for fmt in ('%H:%M', '%I:%M %p', '%I:%M%p', '%H:%M:%S'):
        try:
            return datetime.datetime.strptime(s, fmt).time()
        except ValueError:
            pass
    return datetime.time(18, 30)


class ScheduleGeneratorService:
    def __init__(
        self,
        season: Season,
        start_date: datetime.date,
        game_days: List[int],
        time_slots: List[datetime.time],
        venues: List[str],
        blackout_dates: Set[datetime.date] = None,
        protect_wednesdays: bool = False,
        protect_sunday_mornings: bool = False,
        double_round_robin: bool = False,
        add_weather_buffer: bool = True,
        buffer_weeks_count: int | None = None,
        buffer_week_override: int | None = None,
    ):
        self.season = season
        self.start_date = start_date
        self.game_days = sorted(list(set(game_days))) if game_days else [1, 3]  # Default Tue, Thu
        self.time_slots = sorted(list(set(time_slots))) if time_slots else [datetime.time(18, 30)]
        self.venues = [v.strip() for v in venues if v.strip()] or ["Main Gym / Field 1"]
        self.blackout_dates = blackout_dates or set()
        self.protect_wednesdays = protect_wednesdays
        self.protect_sunday_mornings = protect_sunday_mornings
        self.double_round_robin = double_round_robin
        self.buffer_weeks_count = (
            max(0, int(buffer_weeks_count))
            if buffer_weeks_count is not None
            else (1 if add_weather_buffer else 0)
        )
        self.buffer_week_override = buffer_week_override
        self.add_weather_buffer = self.buffer_weeks_count > 0

    def generate_round_robin_pairings(self, teams: List[Team]) -> List[List[Tuple[Team, Team]]]:
        """Generate balanced home/away round robin pairings using circle method."""
        rotation = list(teams)
        if len(rotation) % 2 == 1:
            rotation.append(None)  # Bye week

        n = len(rotation)
        num_rounds = n - 1
        half = n // 2

        rounds_matchups = []
        for r in range(num_rounds):
            week_pairs = []
            for i in range(half):
                t1 = rotation[i]
                t2 = rotation[n - 1 - i]
                if t1 is not None and t2 is not None:
                    # Alternate home/away each round
                    if r % 2 == 1 and i == 0:
                        week_pairs.append((t2, t1))
                    else:
                        week_pairs.append((t1, t2))
            rounds_matchups.append(week_pairs)
            rotation = [rotation[0]] + [rotation[-1]] + rotation[1:-1]

        if self.double_round_robin:
            second_half = [[(t2, t1) for (t1, t2) in week] for week in rounds_matchups]
            rounds_matchups.extend(second_half)

        return rounds_matchups

    def get_week_slots(self, week_base_monday: datetime.date) -> List[Tuple[datetime.datetime, str]]:
        """
        Generate chronological (datetime, venue) slots for a given calendar week,
        honoring blackout dates, Wednesday service protections, and Sunday morning protections.
        """
        slots = []
        # Check all days of that week (Monday to Sunday)
        for offset in range(7):
            cur_date = week_base_monday + datetime.timedelta(days=offset)
            weekday = cur_date.weekday()

            if weekday not in self.game_days:
                continue

            if cur_date in self.blackout_dates:
                continue

            for t in self.time_slots:
                # Wednesday evening protection (typically services start 6:00/6:30 PM)
                if self.protect_wednesdays and weekday == 2 and t >= datetime.time(17, 0):
                    continue

                # Sunday morning protection (Sunday worship services)
                if self.protect_sunday_mornings and weekday == 6 and t < datetime.time(13, 0):
                    continue

                for v in self.venues:
                    dt = datetime.datetime.combine(cur_date, t)
                    slots.append((timezone.make_aware(dt) if timezone.is_naive(dt) else dt, v))

        return sorted(slots, key=lambda s: (s[0], s[1]))

    def plan_schedule(self) -> List[Dict[str, Any]]:
        """
        Produce a list of planned game dictionaries without writing to the database.
        Each entry has: week_number, team1, team2, date, location, notes.
        """
        teams = list(self.season.teams.all())
        if len(teams) < 2:
            return []

        rounds_matchups = self.generate_round_robin_pairings(teams)
        pause_after_rounds, has_pre_playoff_buffer = compute_buffer_pause_rounds(
            len(rounds_matchups),
            self.buffer_weeks_count,
            self.buffer_week_override,
        )

        # Find the Monday corresponding to start_date
        monday_offset = self.start_date.weekday()
        week_monday = self.start_date - datetime.timedelta(days=monday_offset)

        planned_games = []
        week_idx = 1

        for round_idx, matchups in enumerate(rounds_matchups, start=1):
            # Advance to find a week that has available slots
            slots = []
            while not slots:
                slots = self.get_week_slots(week_monday)
                if not slots:
                    week_monday += datetime.timedelta(days=7)

            # Assign matchups to slots
            for slot_idx, (home, away) in enumerate(matchups):
                # Cycle or advance slots if more matchups than slots in week
                cur_slot = slots[slot_idx % len(slots)]
                # If slot_idx >= len(slots), add hours to prevent collision
                extra_hours = (slot_idx // len(slots)) * 2
                game_dt = cur_slot[0] + datetime.timedelta(hours=extra_hours)
                venue = cur_slot[1]

                planned_games.append({
                    'week_number': week_idx,
                    'team1': home,
                    'team2': away,
                    'date': game_dt,
                    'location': venue,
                    'notes': f"Week {week_idx} Matchup",
                })

            week_idx += 1
            week_monday += datetime.timedelta(days=7)
            if round_idx in pause_after_rounds:
                week_monday += datetime.timedelta(days=7)

        self.planned_buffer_summary = {
            'pause_after_rounds': sorted(pause_after_rounds),
            'has_pre_playoff_buffer': has_pre_playoff_buffer,
        }
        return planned_games

    @transaction.atomic
    def execute_and_save(self, clear_existing_scheduled: bool = True) -> int:
        """
        Executes the planning algorithm and commits newly scheduled games into the database.
        """
        if clear_existing_scheduled:
            self.season.games.filter(status='scheduled', game_type='regular').delete()

        planned = self.plan_schedule()
        games_to_create = []
        for p in planned:
            games_to_create.append(
                Game(
                    season=self.season,
                    team1=p['team1'],
                    team2=p['team2'],
                    date=p['date'],
                    location=p['location'],
                    game_type='regular',
                    status='scheduled',
                    week_number=p['week_number'],
                    notes=p['notes'],
                )
            )

        if games_to_create:
            Game.objects.bulk_create(games_to_create)

        # Save configuration to season
        self.season.has_weather_buffer_week = self.add_weather_buffer
        self.season.schedule_config = {
            'game_days': self.game_days,
            'time_slots': [t.strftime('%H:%M') for t in self.time_slots],
            'venues': self.venues,
            'protect_wednesdays': self.protect_wednesdays,
            'protect_sunday_mornings': self.protect_sunday_mornings,
            'double_round_robin': self.double_round_robin,
        }
        self.season.save(update_fields=['has_weather_buffer_week', 'schedule_config'])

        return len(games_to_create)
