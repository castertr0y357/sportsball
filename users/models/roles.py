from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone


class UserRoleAssignment(models.Model):
    """
    Scoped, season-aware role assignment granting a user elevated permissions
    within a specific league, season, team, or organization, with automatic
    expiration once the target season ends or expires_at is reached.
    """

    ROLE_CHOICES = [
        ('coach', 'Head Coach / Captain'),
        ('assistant_coach', 'Assistant Coach'),
        ('referee', 'Official / Umpire'),
        ('scorekeeper', 'Scorekeeper'),
        ('church_admin', 'Organization Admin'),
        ('league_admin', 'League Commissioner'),
        ('committee', 'Program Committee'),
    ]

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='role_assignments',
    )
    role = models.CharField(max_length=25, choices=ROLE_CHOICES, db_index=True)
    league = models.ForeignKey(
        'leagues.League',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='role_assignments',
    )
    season = models.ForeignKey(
        'leagues.Season',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='role_assignments',
    )
    team = models.ForeignKey(
        'leagues.Team',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='role_assignments',
    )
    church = models.ForeignKey(
        'core.Church',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='role_assignments',
    )
    expires_at = models.DateField(
        null=True,
        blank=True,
        help_text="Optional explicit expiration date; otherwise expires when season ends.",
    )
    is_active = models.BooleanField(default=True, db_index=True)
    granted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='granted_roles',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        scope_parts = []
        if self.team_id:
            scope_parts.append(self.team.name)
        elif self.season_id:
            scope_parts.append(self.season.name)
        elif self.league_id:
            scope_parts.append(self.league.name)
        elif self.church_id:
            scope_parts.append(self.church.name)
        else:
            scope_parts.append("Platform-Wide")
        return f"{self.user} — {self.get_role_display()} ({', '.join(scope_parts)})"

    def is_currently_valid(self, as_of=None) -> bool:
        """Returns True only if active and not past explicit expiry or season end."""
        if not self.is_active:
            return False
        today = as_of or timezone.localdate()
        if self.expires_at and today > self.expires_at:
            return False
        eff_season = self.season or (self.team.season if self.team_id else None)
        if eff_season:
            if not eff_season.current:
                return False
            if eff_season.end_date and today > eff_season.end_date:
                return False
        return True

    @classmethod
    def active_queryset(cls, as_of=None):
        """Returns assignments that are active and have not auto-expired."""
        today = as_of or timezone.localdate()
        return cls.objects.filter(is_active=True).filter(
            Q(expires_at__isnull=True) | Q(expires_at__gte=today),
            Q(season__isnull=True) | Q(season__current=True, season__end_date__gte=today),
            Q(team__isnull=True) | Q(team__season__current=True, team__season__end_date__gte=today),
        )
