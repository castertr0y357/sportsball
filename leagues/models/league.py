"""League domain model defining sport configurations, rules, and commissioner policies."""
from __future__ import annotations
from django.db import models
from django.conf import settings


class League(models.Model):
    SPORT_CHOICES = [
        ('basketball', 'Basketball'),
        ('softball', 'Softball'),
        ('baseball', 'Baseball'),
        ('volleyball', 'Volleyball'),
        ('flag_football', 'Flag Football'),
        ('soccer', 'Soccer'),
        ('pickleball', 'Pickleball'),
        ('cornhole', 'Cornhole'),
        ('other', 'Other Fellowship Sport'),
    ]

    DIVISION_CHOICES = [
        ('coed', 'Co-Ed'),
        ('mens', "Men's"),
        ('womens', "Women's"),
    ]

    name = models.CharField(max_length=100)
    sport = models.CharField(max_length=30, choices=SPORT_CHOICES, default='basketball')
    gender_division = models.CharField(max_length=15, choices=DIVISION_CHOICES, default='coed')
    is_active = models.BooleanField(default=True)
    description = models.TextField()
    rules = models.TextField(blank=True, help_text="League rules, sportsmanship covenant, and game format")
    discord_webhook_url = models.URLField(
        blank=True,
        help_text="Discord Webhook URL for league-wide score & rainout announcements"
    )
    # Clock toggles & settings
    enable_game_clock = models.BooleanField(
        default=False,
        help_text="Show master game/period countdown clock (typically True for basketball/football/soccer)"
    )
    default_period_minutes = models.PositiveIntegerField(
        default=20,
        help_text="Minutes per half/quarter/period (e.g., 20 for basketball/football)"
    )
    enable_flag_football_clocks = models.BooleanField(
        default=False,
        help_text="Enable Flag Football 25s play clock and QB 7s pass/rush countdown"
    )
    enable_time_limit_clock = models.BooleanField(
        default=False,
        help_text="Optional overall game limit countdown (e.g. 55-min softball limit)"
    )
    enable_timeout_clock = models.BooleanField(
        default=True,
        help_text="Enable 1-tap 30s/60s timeout countdown timer"
    )
    # League Policies: Minimum Lineup, Substitutes & Minor Players
    min_players_to_play = models.PositiveIntegerField(
        default=8,
        help_text="Minimum active players required to field a legal lineup without forfeit (e.g., 8 for softball, 5 for basketball)."
    )
    allow_emergency_subs = models.BooleanField(
        default=False,
        help_text="Allow teams to use approved guest/substitute players to prevent regular-season forfeits."
    )
    allow_minors = models.BooleanField(
        default=False,
        help_text="Permit players under 18 to participate with verified parental guardian waiver."
    )
    # Configurable Sportsmanship Thresholds for Season Re-Invitation
    sportsmanship_good_threshold = models.DecimalField(
        max_digits=3, decimal_places=2, default=4.00,
        help_text="Minimum average score for automatic renewal invitation (e.g., 4.00)"
    )
    sportsmanship_review_threshold = models.DecimalField(
        max_digits=3, decimal_places=2, default=3.00,
        help_text="Scores between review and good threshold require committee review before re-invitation."
    )
    
    # Sport & Rule Engine Presets
    inning_run_limit = models.PositiveIntegerField(
        null=True, blank=True, default=5,
        help_text="Max runs per half-inning before automatic side retirement (e.g. 5). Leave blank for unlimited."
    )
    unlimited_runs_final_inning = models.BooleanField(
        default=True,
        help_text="Allow unlimited runs in final scheduled regulation inning (e.g. 7th inning)."
    )
    allow_hr_over_inning_run_limit = models.BooleanField(
        default=False,
        help_text="Allow over-the-fence home runs to exceed the per-inning run cap."
    )
    home_run_limit_per_game = models.PositiveIntegerField(
        null=True, blank=True, default=None,
        help_text="Max over-the-fence home runs per team per game; additional over-the-fence HRs are automatic outs. Leave blank for unlimited."
    )
    FLAG_FIELD_LENGTH_CHOICES = [
        (50, '50 Yards (5v5)'),
        (60, '60 Yards (7v7)'),
        (80, '80 Yards (7v7 / 8v8)'),
    ]
    flag_field_length = models.PositiveIntegerField(
        choices=FLAG_FIELD_LENGTH_CHOICES,
        default=60,
        help_text="Flag football field length in yards (excluding end zones)."
    )
    mercy_rule_tier1_runs = models.PositiveIntegerField(
        null=True, blank=True, default=20,
        help_text="Run lead for tier 1 mercy rule (e.g. 20 runs)."
    )
    mercy_rule_tier1_inning = models.PositiveIntegerField(
        null=True, blank=True, default=3,
        help_text="Inning after which tier 1 mercy rule applies (e.g. 3rd inning)."
    )
    mercy_rule_tier2_runs = models.PositiveIntegerField(
        null=True, blank=True, default=15,
        help_text="Run lead for tier 2 mercy rule (e.g. 15 runs)."
    )
    mercy_rule_tier2_inning = models.PositiveIntegerField(
        null=True, blank=True, default=4,
        help_text="Inning after which tier 2 mercy rule applies (e.g. 4th inning)."
    )
    mercy_rule_tier3_runs = models.PositiveIntegerField(
        null=True, blank=True, default=10,
        help_text="Run lead for tier 3 mercy rule (e.g. 10 runs)."
    )
    mercy_rule_tier3_inning = models.PositiveIntegerField(
        null=True, blank=True, default=5,
        help_text="Inning after which tier 3 mercy rule applies (e.g. 5th inning)."
    )
    enforce_mercy_rule_in_playoffs = models.BooleanField(
        default=False,
        help_text="Enforce mercy rules in playoff games (defaults to False so championships play out)."
    )
    softball_count_1_1_start = models.BooleanField(
        default=True,
        help_text="Batters start each plate appearance with 1 Ball and 1 Strike (church slowpitch standard)."
    )
    allow_courtesy_foul = models.BooleanField(
        default=True,
        help_text="Batters receive 1 courtesy waste foul on 2 strikes before strike 3 is called."
    )
    enable_international_tiebreaker = models.BooleanField(
        default=False,
        help_text="In extra innings, start half-innings with last out placed on 2nd base."
    )
    enable_time_limit_alert = models.BooleanField(
        default=False,
        help_text="Display warning when time limit is reached."
    )
    game_time_limit_minutes = models.PositiveIntegerField(
        default=55, null=True, blank=True,
        help_text="Scheduled game length in minutes."
    )
    no_new_inning_minutes = models.PositiveIntegerField(
        default=50, null=True, blank=True,
        help_text="Minutes mark after which no new inning may begin."
    )
    basketball_stop_clock_margin = models.PositiveIntegerField(
        default=10, null=True, blank=True,
        help_text="Point margin threshold to convert running clock to stop clock in final 2 minutes."
    )
    foul_out_limit = models.PositiveIntegerField(
        default=5,
        help_text="Personal fouls limit before player disqualification."
    )
    volleyball_set_cap = models.PositiveIntegerField(
        default=27, null=True, blank=True,
        help_text="Maximum hard score cap on standard 25-point set."
    )
    volleyball_tiebreak_cap = models.PositiveIntegerField(
        default=17, null=True, blank=True,
        help_text="Maximum hard score cap on deciding 15-point set."
    )

    admin = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='leagues'
    )
    is_practice = models.BooleanField(default=False, db_index=True)
    voice_pack = models.ForeignKey(
        'leagues.VoicePack',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='leagues',
        help_text="Default voice announcer pack for games in this league"
    )
    master_officials_pool = models.ManyToManyField(
        settings.AUTH_USER_MODEL,
        blank=True,
        related_name='master_officiating_leagues',
        help_text="Master pool of certified officials eligible for assignment across seasons in this league"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['name']

    @property
    def is_diamond_sport(self):
        """Softball and Baseball have innings, outs, base diamonds, and at-bats."""
        return self.sport in ('softball', 'baseball')

    @property
    def score_label(self):
        """Dynamic scoring label depending on sport."""
        if self.sport in ('softball', 'baseball'):
            return "Runs"
        elif self.sport in ('soccer',):
            return "Goals"
        return "Points"

    @property
    def period_label(self):
        """Inning, Quarter, Half, or Set."""
        if self.sport in ('softball', 'baseball'):
            return "Inning"
        elif self.sport in ('basketball',):
            return "Quarter"
        elif self.sport in ('volleyball', 'pickleball'):
            return "Set / Game"
        elif self.sport in ('soccer', 'flag_football'):
            return "Half"
        return "Period"

    def check_gender_eligibility(self, user) -> tuple[bool, str | None]:
        """Validate whether a user meets the league's division requirements."""
        if self.gender_division == 'coed':
            return True, None
        user_gender = getattr(user, 'gender', '') or ''
        if not user_gender:
            return False, "missing_gender"
        if self.gender_division == 'mens' and user_gender != 'M':
            return False, "This league is restricted to Men's division players."
        if self.gender_division == 'womens' and user_gender != 'F':
            return False, "This league is restricted to Women's division players."
        return True, None

    def get_position_choices(self) -> list[tuple[str, str]]:
        """Return sport-appropriate position choices for player registration."""
        if self.sport in ('softball', 'baseball'):
            return [
                ('P', 'Pitcher (P)'),
                ('C', 'Catcher (C)'),
                ('1B', 'First Base (1B)'),
                ('2B', 'Second Base (2B)'),
                ('3B', 'Third Base (3B)'),
                ('SS', 'Shortstop (SS)'),
                ('OF', 'Outfield (OF)'),
                ('DH/Utility', 'DH / Utility'),
            ]
        if self.sport == 'basketball':
            return [
                ('PG', 'Point Guard (PG)'),
                ('SG', 'Shooting Guard (SG)'),
                ('SF', 'Small Forward (SF)'),
                ('PF', 'Power Forward (PF)'),
                ('C', 'Center (C)'),
            ]
        if self.sport == 'flag_football':
            return [
                ('QB', 'Quarterback (QB)'),
                ('WR', 'Wide Receiver (WR)'),
                ('RB', 'Running Back (RB)'),
                ('Center', 'Center / Snapper'),
                ('DB/Safety', 'DB / Safety'),
                ('Rusher', 'Pass Rusher'),
            ]
        if self.sport == 'volleyball':
            return [
                ('Setter', 'Setter'),
                ('Outside Hitter', 'Outside Hitter'),
                ('Middle Blocker', 'Middle Blocker'),
                ('Opposite', 'Opposite Hitter'),
                ('Libero/DS', 'Libero / Defensive Specialist'),
            ]
        if self.sport == 'soccer':
            return [
                ('GK', 'Goalkeeper (GK)'),
                ('Defender', 'Defender'),
                ('Midfielder', 'Midfielder'),
                ('Forward', 'Forward'),
            ]
        return [
            ('All-Around', 'All-Around'),
            ('Offense', 'Offense'),
            ('Defense', 'Defense'),
        ]

    def __str__(self):
        return f"{self.name} ({self.get_sport_display()})"


