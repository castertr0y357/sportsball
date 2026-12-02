"""Forms for managing leagues, seasons, venue relocations, and automated scheduling."""
from __future__ import annotations
import datetime
from datetime import timedelta
from django.db.models import Q
from leagues.services.scheduler import parse_time_str
from django import forms
from django.utils import timezone
from leagues.models import League, Season, LeagueVenue, Team
from users.models import CustomUser


class LeagueForm(forms.ModelForm):
    class Meta:
        model = League
        fields = ['name', 'sport', 'gender_division', 'min_players_to_play', 'admin', 'description', 'rules', 'discord_webhook_url']
        labels = {
            'admin': 'League Commissioner',
            'gender_division': 'Division',
            'min_players_to_play': 'Minimum Players to Play',
        }
        widgets = {
            'description': forms.Textarea(attrs={'rows': 3}),
            'rules': forms.Textarea(attrs={'rows': 4}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        q_filter = (
            Q(role__in=['admin', 'league_admin', 'committee'])
            | Q(role_assignments__role__in=['league_admin', 'committee'], role_assignments__is_active=True)
            | Q(is_superuser=True)
        )
        if self.instance and getattr(self.instance, 'admin_id', None):
            q_filter = q_filter | Q(id=self.instance.admin_id)
        self.fields['min_players_to_play'].required = False
        self.fields['admin'].queryset = (
            CustomUser.objects
            .filter(q_filter)
            .distinct()
            .order_by('first_name', 'last_name', 'username')
        )

    def clean_min_players_to_play(self):
        value = self.cleaned_data.get('min_players_to_play')
        if value is None:
            return getattr(self.instance, 'min_players_to_play', None) or 8
        return value


class SeasonForm(forms.ModelForm):
    class Meta:
        model = Season
        fields = [
            'name', 'start_date', 'end_date', 'current',
            'registration_open', 'registration_fee', 'max_roster_size',
            'discord_webhook_url', 'venmo_handle', 'cashapp_handle', 'paypal_link',
        ]
        widgets = {
            'start_date': forms.DateInput(attrs={'type': 'date'}),
            'end_date': forms.DateInput(attrs={'type': 'date'}),
        }




GAME_DAY_CHOICES = [
    ('0', 'Mon'),
    ('1', 'Tue'),
    ('2', 'Wed'),
    ('3', 'Thu'),
    ('4', 'Fri'),
    ('5', 'Sat'),
    ('6', 'Sun'),
]


class ScheduleGeneratorForm(forms.Form):
    start_date = forms.DateField(
        label="League Start Date",
        widget=forms.DateInput(attrs={'type': 'date', 'class': 'form-input'}),
        initial=datetime.date.today,
        required=False,
        help_text="Date for Week 1 games (e.g. your opening game day)"
    )
    # Legacy field compatibility
    start_datetime = forms.DateTimeField(
        required=False,
        widget=forms.HiddenInput()
    )
    game_days = forms.MultipleChoiceField(
        label="Game Days of the Week",
        choices=GAME_DAY_CHOICES,
        initial=['1', '3'],  # Tuesday & Thursday default
        widget=forms.CheckboxSelectMultiple(attrs={'class': 'form-checkbox-group'}),
        required=False,
        help_text="Days of the week when games will be hosted"
    )
    time_slots = forms.CharField(
        label="Daily Game Time Slots",
        initial="18:30, 19:45",
        required=False,
        widget=forms.TextInput(attrs={'class': 'form-input'}),
        help_text="Comma-separated game start times (e.g. 18:30, 19:45 or 9:00 AM, 10:15 AM)"
    )
    venues = forms.CharField(
        label="Courts / Fields / Venues",
        initial="Court 1\nCourt 2",
        required=False,
        widget=forms.Textarea(attrs={'rows': 3, 'class': 'form-input'}),
        help_text="List venues or courts (one per line). Multiple venues enable parallel simultaneous games."
    )
    # Legacy field compatibility
    location = forms.CharField(
        max_length=200,
        required=False,
        widget=forms.HiddenInput()
    )
    blackout_dates = forms.CharField(
        label="Blackout Dates (Skip)",
        required=False,
        widget=forms.TextInput(attrs={'class': 'form-input', 'placeholder': 'YYYY-MM-DD, YYYY-MM-DD'}),
        help_text="Comma-separated dates to skip (e.g. revival weeks, holiday weekends)"
    )
    protect_wednesdays = forms.BooleanField(
        label="Protect Wednesday Evenings",
        initial=False,
        required=False,
        help_text="Optional: skip Wednesday games at or after 5:00 PM."
    )
    protect_sunday_mornings = forms.BooleanField(
        label="Protect Sunday Mornings",
        initial=False,
        required=False,
        help_text="Optional: skip Sunday games before 1:00 PM."
    )
    double_round_robin = forms.BooleanField(
        label="Double Round Robin (Home & Away)",
        initial=False,
        required=False,
        help_text="Each team plays every other team twice (home & away)."
    )
    add_weather_buffer = forms.BooleanField(
        label="Reserve Weather Buffer Week",
        initial=True,
        required=False,
        help_text="Legacy flag synced from buffer_weeks_count."
    )
    buffer_weeks_count = forms.IntegerField(
        label="Buffer / Makeup Weeks",
        min_value=0,
        max_value=6,
        initial=1,
        required=False,
        widget=forms.NumberInput(attrs={'min': 0, 'max': 6}),
        help_text="1 reserves a week before playoffs; 2+ spaces mid-season rest/makeup weeks plus pre-playoffs."
    )
    buffer_week_override = forms.IntegerField(
        label="Override Buffer Week (After Week #)",
        min_value=1,
        max_value=30,
        required=False,
        widget=forms.NumberInput(attrs={'min': 1, 'max': 30, 'placeholder': 'Auto (Before Playoffs)'}),
        help_text="Optional when 1 buffer week is set: insert break after this regular-season week instead."
    )
    clear_existing_scheduled = forms.BooleanField(
        label="Clear Existing Unplayed Games",
        initial=True,
        required=False,
        help_text="Replace previously generated scheduled games that have not been scored yet."
    )

    def clean(self):
        cleaned_data = super().clean()
        start_date = cleaned_data.get('start_date')
        start_dt = cleaned_data.get('start_datetime')
        if not start_date and start_dt:
            start_date = start_dt.date()
            cleaned_data['start_date'] = start_date
        elif not start_date:
            cleaned_data['start_date'] = datetime.date.today()

        venues_raw = cleaned_data.get('venues', '').strip()
        location_raw = cleaned_data.get('location', '').strip()
        if not venues_raw and location_raw:
            venues_list = [location_raw]
        elif venues_raw:
            venues_list = [v.strip() for v in venues_raw.splitlines() if v.strip()]
        else:
            venues_list = ["Court 1", "Court 2"]
        cleaned_data['parsed_venues'] = venues_list

        raw_days = cleaned_data.get('game_days') or ['1', '3']
        cleaned_data['parsed_game_days'] = [int(d) for d in raw_days if str(d).isdigit()] or [1, 3]

        raw_slots = cleaned_data.get('time_slots', '')
        slots = []
        if raw_slots:
            for part in raw_slots.split(','):
                part = part.strip()
                if part:
                    slots.append(parse_time_str(part))
        cleaned_data['parsed_time_slots'] = slots or [datetime.time(18, 30)]

        raw_blackouts = cleaned_data.get('blackout_dates', '')
        blackouts = set()
        if raw_blackouts:
            for part in raw_blackouts.split(','):
                part = part.strip()
                if not part:
                    continue
                for fmt in ('%Y-%m-%d', '%m/%d/%Y', '%Y/%m/%d'):
                    try:
                        blackouts.add(datetime.datetime.strptime(part, fmt).date())
                        break
                    except ValueError:
                        pass
        cleaned_data['parsed_blackout_dates'] = blackouts

        raw_buf_count = self.data.get('buffer_weeks_count') if hasattr(self, 'data') else None
        if raw_buf_count not in (None, ''):
            buf_count = cleaned_data.get('buffer_weeks_count') or 0
        else:
            buf_count = 1 if cleaned_data.get('add_weather_buffer', True) else 0
        cleaned_data['parsed_buffer_weeks_count'] = max(0, int(buf_count))
        cleaned_data['add_weather_buffer'] = cleaned_data['parsed_buffer_weeks_count'] > 0

        return cleaned_data



class VenueRelocationForm(forms.Form):
    action_type = forms.ChoiceField(
        choices=[('relocate', 'Relocate to Alternate Venue'), ('postpone', 'Postpone All Games')],
        initial='relocate'
    )
    new_venue_id = forms.IntegerField(required=False)
    target_date = forms.DateField(required=False, widget=forms.DateInput(attrs={'type': 'date'}))
    reason = forms.CharField(required=False, widget=forms.TextInput(attrs={'placeholder': 'e.g. Field flooded, maintenance'}))


