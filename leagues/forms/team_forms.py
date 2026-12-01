"""Forms for church team creation and season player registrations."""
from __future__ import annotations
from django import forms
from leagues.models import Team, SeasonRegistration
from core.models import Church
from users.models import CustomUser
from django.db.models import Q


class TeamForm(forms.ModelForm):
    class Meta:
        model = Team
        fields = ['name', 'church', 'captain', 'team_color']
        labels = {
            'church': 'Organization',
        }
        help_texts = {
            'church': '',
        }
        widgets = {
            'team_color': forms.TextInput(attrs={'placeholder': 'e.g. Royal Blue'}),
        }

    def __init__(self, *args, user=None, target_church=None, **kwargs):
        super().__init__(*args, **kwargs)
        if user and not user.is_overall_commissioner:
            # Church commissioner can only register for their church
            effective_church = target_church or user.managed_churches.first() or user.church
            if effective_church:
                self.fields['church'].queryset = Church.objects.filter(id=effective_church.id)
                self.fields['church'].initial = effective_church
                self.fields['church'].empty_label = None
                self.fields['captain'].queryset = CustomUser.objects.filter(
                    Q(church=effective_church) | Q(role__in=['coach', 'player', 'church_admin'])
                ).distinct()
        else:
            self.fields['captain'].queryset = CustomUser.objects.filter(
                role__in=['coach', 'player', 'church_admin', 'admin']
            ).distinct()

        if self.instance and self.instance.pk:
            self.fields['captain'].queryset = (
                CustomUser.objects
                .filter(Q(teams=self.instance) | Q(id=self.instance.captain_id))
                .distinct()
                .order_by('first_name', 'last_name', 'username')
            )


class SeasonRegistrationForm(forms.ModelForm):
    preferred_positions_choices = forms.MultipleChoiceField(
        label="Preferred Positions",
        required=False,
        widget=forms.CheckboxSelectMultiple,
        help_text="Select one or more positions you prefer to play",
    )

    class Meta:
        model = SeasonRegistration
        fields = ['preferred_team', 'skill_level', 'waiver_agreed', 'notes']
        labels = {
            'waiver_agreed': 'I agree to the season liability waiver and sportsmanship code',
            'skill_level': 'Skill Level',
        }
        widgets = {
            'notes': forms.TextInput(attrs={
                'placeholder': "e.g. Work duties mean I'm on call and may occasionally leave early",
            }),
        }

    def __init__(self, *args, season=None, **kwargs):
        super().__init__(*args, **kwargs)
        if season is not None:
            teams_qs = Team.objects.filter(season=season).order_by('name')
            self.fields['preferred_team'].queryset = teams_qs
            self.fields['preferred_team'].empty_label = (
                "Free Agent (place me on any team needing players)"
                if teams_qs.exists()
                else "Free Agent (no teams created yet)"
            )
            self.fields['preferred_team'].help_text = "Choose a team or leave as Free Agent"
            self.fields['preferred_positions_choices'].choices = season.league.get_position_choices()
        else:
            self.fields['preferred_positions_choices'].choices = []

        if self.instance and self.instance.pk and self.instance.preferred_positions:
            self.initial['preferred_positions_choices'] = [
                p.strip() for p in self.instance.preferred_positions.split(',') if p.strip()
            ]


