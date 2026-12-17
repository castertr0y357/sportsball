from django.db import models
from django.db.models import Q
from django.contrib.auth.models import AbstractUser
from django.core.exceptions import ValidationError
from django.core.validators import FileExtensionValidator
from django.utils import timezone


def validate_audio_file_size(file):
    max_mb = 8
    if hasattr(file, 'size') and file.size and file.size > max_mb * 1024 * 1024:
        raise ValidationError(f"Audio file size cannot exceed {max_mb} MB (uploaded {file.size / (1024 * 1024):.1f} MB).")


class CustomUser(AbstractUser):
    ROLE_CHOICES = [
        ('player', 'Player'),
        ('coach', 'Team Captain / Coach'),
        ('church_admin', 'Church Commissioner'),
        ('referee', 'Referee / Scorekeeper'),
        ('league_admin', 'League Commissioner'),
        ('committee', 'Program Committee'),
        ('admin', 'Overall Commissioner'),
    ]

    role = models.CharField(max_length=20, choices=ROLE_CHOICES, default='player')
    church = models.ForeignKey(
        'core.Church',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='members',
        help_text="Home church affiliation"
    )
    phone = models.CharField(max_length=30, blank=True)
    emergency_contact_name = models.CharField(max_length=120, blank=True)
    emergency_contact_phone = models.CharField(max_length=30, blank=True)
    GENDER_CHOICES = [
        ('M', 'Male'),
        ('F', 'Female'),
        ('O', 'Other / Unspecified'),
    ]
    gender = models.CharField(max_length=10, choices=GENDER_CHOICES, blank=True, default='')
    preferred_position = models.CharField(max_length=50, blank=True, help_text="e.g. Shortstop, 1st Base, Setter")
    jersey_number = models.PositiveIntegerField(null=True, blank=True)
    bio = models.TextField(blank=True)
    is_sub_available = models.BooleanField(
        default=False,
        help_text="Available as an emergency substitute player this week"
    )
    is_free_agent = models.BooleanField(
        default=False,
        help_text="Looking for a team to join"
    )
    waiver_signed = models.BooleanField(default=False)
    waiver_signed_at = models.DateTimeField(null=True, blank=True)
    waiver_signature = models.CharField(max_length=150, blank=True)

    # Minor / Youth Safeguards & Parental Guardian Consent
    birthdate = models.DateField(null=True, blank=True, help_text="Birthdate to verify youth/minor eligibility")
    parent_guardian = models.ForeignKey(
        'self',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='minor_dependents',
        help_text="Registered parent/guardian account if participant is a minor"
    )
    parent_guardian_name = models.CharField(max_length=150, blank=True, help_text="Full legal name of parent or legal guardian")
    parent_guardian_phone = models.CharField(max_length=30, blank=True, help_text="Parent or guardian emergency contact phone")
    parent_signed_waiver = models.BooleanField(default=False, help_text="Parent/guardian digital liability covenant signature")
    parent_waiver_signed_at = models.DateTimeField(null=True, blank=True)
    parent_waiver_signature = models.CharField(max_length=150, blank=True)

    # Disciplinary & Permanent Expulsion
    is_expelled = models.BooleanField(default=False, help_text="Permanent league ban / expulsion")
    expulsion_reason = models.TextField(blank=True, help_text="Official rationale recorded by league committee")

    # Walk-up song fields for Softball / Baseball
    walkup_song_title = models.CharField(
        max_length=150,
        blank=True,
        help_text="Song title & artist (e.g., 'Eye of the Tiger - Survivor')"
    )
    walkup_song_file = models.FileField(
        upload_to='walkup_songs/',
        blank=True,
        null=True,
        validators=[
            FileExtensionValidator(allowed_extensions=['mp3', 'wav', 'm4a', 'ogg', 'aac']),
            validate_audio_file_size,
        ],
        help_text="Upload an audio file (MP3, WAV, M4A, OGG, max 8MB) for offline ballpark playback"
    )
    walkup_start_seconds = models.PositiveIntegerField(
        default=0,
        help_text="Start time in seconds where the walk-up clip should begin"
    )
    walkup_duration_seconds = models.PositiveIntegerField(
        default=12,
        help_text="How many seconds the walk-up clip should play (e.g., 12 seconds)"
    )
    active_walkup_track = models.ForeignKey(
        'users.AudioTrack',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='+',
        help_text="Active precision walk-up track"
    )

    # Phonetic pronunciation & Custom Announcer Voice Intro
    phonetic_name = models.CharField(
        max_length=150,
        blank=True,
        help_text="Phonetic pronunciation for stadium PA (e.g. 'Josh PEE-ter-sen')"
    )
    custom_announcer_clip = models.FileField(
        upload_to='announcer_clips/',
        blank=True,
        null=True,
        validators=[
            FileExtensionValidator(allowed_extensions=['mp3', 'wav', 'm4a', 'ogg', 'aac']),
            validate_audio_file_size,
        ],
        help_text="Custom pre-recorded stadium announcer intro (e.g. 'Now batting, #12, Josh Peterson')"
    )

    def get_active_walkup(self) -> dict:
        """
        Returns active walk-up audio playback dictionary:
        {'title': str, 'url': str, 'start': float, 'duration': float, 'is_vetoed': bool, 'veto_reason': str}
        """
        if self.active_walkup_track:
            track = self.active_walkup_track
            if track.is_vetoed:
                if track.replacement_track and not track.replacement_track.is_vetoed:
                    url, start, dur = track.replacement_track.get_effective_playback()
                    return {
                        'title': track.replacement_track.title,
                        'url': url,
                        'start': start,
                        'duration': dur,
                        'is_vetoed': False,
                        'veto_reason': '',
                    }
                return {
                    'title': track.title,
                    'url': '',
                    'start': 0.0,
                    'duration': 0.0,
                    'is_vetoed': True,
                    'veto_reason': track.veto_reason,
                }
            url, start, dur = track.get_effective_playback()
            return {
                'title': track.title,
                'url': url,
                'start': start,
                'duration': dur,
                'is_vetoed': False,
                'veto_reason': '',
            }

        url = self.walkup_song_file.url if self.walkup_song_file else ''
        return {
            'title': self.walkup_song_title,
            'url': url,
            'start': float(self.walkup_start_seconds or 0),
            'duration': float(self.walkup_duration_seconds or 12),
            'is_vetoed': False,
            'veto_reason': '',
        }

    def sign_waiver(self, signature_name: str):
        self.waiver_signed = True
        self.waiver_signed_at = timezone.now()
        self.waiver_signature = signature_name
        self.save(update_fields=['waiver_signed', 'waiver_signed_at', 'waiver_signature'])

    def sign_parental_waiver(self, signature_name: str, phone: str = '', name: str = ''):
        self.parent_signed_waiver = True
        self.parent_waiver_signed_at = timezone.now()
        self.parent_waiver_signature = signature_name
        if phone:
            self.parent_guardian_phone = phone
        if name:
            self.parent_guardian_name = name
        self.save(update_fields=['parent_signed_waiver', 'parent_waiver_signed_at', 'parent_waiver_signature', 'parent_guardian_phone', 'parent_guardian_name'])

    @property
    def is_minor(self):
        if not self.birthdate:
            return False
        today = timezone.localdate()
        age = today.year - self.birthdate.year - ((today.month, today.day) < (self.birthdate.month, self.birthdate.day))
        return age < 18

    def is_eligible_to_play(self, league=None):
        if self.is_expelled or not self.is_active:
            return False, f"Permanently expelled from league: {self.expulsion_reason or 'Conduct violation'}"
        if league:
            if hasattr(self, 'disciplinary_records'):
                active_penalties = self.disciplinary_records.filter(league=league, status='active')
                for rec in active_penalties:
                    if rec.is_currently_active():
                        if rec.penalty_type == 'game_count':
                            return False, f"Suspended ({rec.remaining_games()} game(s) remaining)"
                        elif rec.penalty_type == 'date_bound':
                            return False, f"Suspended through {rec.suspended_until.strftime('%b %d, %Y')}"
                        elif rec.penalty_type == 'permanent_expulsion':
                            return False, "Expelled by League Committee"
            if self.is_minor and not getattr(league, 'allow_minors', False):
                return False, "Minors are not permitted in this league"
            if self.is_minor and getattr(league, 'allow_minors', False) and not self.parent_signed_waiver:
                return False, "Minor player waiver requires parent/guardian signature"
        return True, "Eligible"

    def active_role_assignments(self):
        """Returns currently valid, non-expired UserRoleAssignment rows for this user."""
        from .roles import UserRoleAssignment
        if not self.is_authenticated:
            return UserRoleAssignment.objects.none()
        return UserRoleAssignment.active_queryset().filter(user=self)

    @property
    def is_overall_commissioner(self):
        """Cross-league management: creates leagues, invites churches, approves bylaws."""
        return self.role in ('admin', 'committee') or self.is_superuser or self.is_staff

    @property
    def is_league_admin(self):
        """Covers Overall Commissioners, Committee, and League-level admins."""
        if self.role in ('admin', 'committee', 'league_admin') or self.is_superuser or self.is_staff:
            return True
        return self.active_role_assignments().filter(role__in=('league_admin', 'committee')).exists()

    @property
    def is_church_commissioner(self):
        """Covers Church Commissioners who represent/lead a church sports program."""
        return (
            self.is_overall_commissioner or
            self.role == 'church_admin' or
            self.managed_churches.exists() or
            self.active_role_assignments().filter(role='church_admin').exists()
        )

    def can_manage_church(self, church):
        if not church:
            return False
        if self.is_overall_commissioner:
            return True
        if church.commissioner_id == self.id or (self.church_id == church.id and self.role == 'church_admin'):
            return True
        return self.active_role_assignments().filter(role='church_admin', church=church).exists()

    def can_manage_league(self, league):
        if not league:
            return False
        if self.is_overall_commissioner:
            return True
        if league.admin_id == self.id:
            return True
        return (
            self.active_role_assignments().filter(role='league_admin', league=league).exists() or
            self.active_role_assignments().filter(role='committee').exists()
        )

    def can_manage_team(self, team):
        if not team or not self.is_authenticated:
            return False
        if self.is_overall_commissioner:
            return True
        if team.league and self.can_manage_league(team.league):
            return True
        if team.church and self.can_manage_church(team.church):
            return True
        if team.captain_id == self.id and (not team.season_id or team.season.current):
            return True
        return self.active_role_assignments().filter(
            role__in=('coach', 'assistant_coach')
        ).filter(
            Q(team=team) |
            Q(team__isnull=True, season=team.season) |
            Q(team__isnull=True, season__isnull=True, league=team.league)
        ).exists()

    @property
    def can_manage_teams(self):
        return (
            self.is_league_admin or
            self.is_church_commissioner or
            self.role == 'coach' or
            self.captained_teams.filter(season__current=True).exists() or
            self.active_role_assignments().filter(
                role__in=('coach', 'assistant_coach', 'league_admin', 'church_admin', 'committee')
            ).exists()
        )

    @property
    def can_record_scores(self):
        return (
            self.is_league_admin or
            self.role in ('referee', 'coach') or
            self.captained_teams.filter(season__current=True).exists() or
            self.active_role_assignments().filter(
                role__in=('coach', 'assistant_coach', 'referee', 'scorekeeper', 'league_admin', 'committee')
            ).exists()
        )

    def can_score_game(self, game):
        if not game or not self.is_authenticated:
            return False
        if getattr(game, 'is_practice', False) and game.active_scorer_id == self.id:
            return True
        if self.is_overall_commissioner:
            return True
        if game.season and game.season.league and self.can_manage_league(game.season.league):
            return True
        if self.role == 'referee':
            return True
        if game.season_id and self.active_role_assignments().filter(
            role__in=('referee', 'scorekeeper')
        ).filter(Q(league__isnull=True) | Q(league=game.season.league)).exists():
            return True
        if hasattr(game, 'official_assignments') and game.official_assignments.filter(official_id=self.id, status__in=('assigned', 'confirmed')).exists():
            return True
        if game.team1 and self.can_manage_team(game.team1):
            return True
        if game.team2 and self.can_manage_team(game.team2):
            return True
        return False

    @property
    def officials_pools(self):
        return getattr(self, 'officiating_seasons', None)

    @property
    def display_name(self):
        full = self.get_full_name().strip()
        return full if full else self.username

    def __str__(self):
        return f"{self.display_name} ({self.get_role_display()})"
