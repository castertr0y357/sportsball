"""
Views for Season management, standings, calendar feeds, and weather rainouts.
"""

from __future__ import annotations
import datetime
import json
from datetime import timedelta
from typing import Any
from django.contrib import messages
from django.db.models import Max
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.generic import ListView, CreateView, DetailView, View
from leagues.models import League, Season, Game, SeasonRegistration, Team
from leagues.forms import SeasonForm
from leagues.views.mixins import LeagueAdminRequiredMixin, SeasonAdminRequiredMixin
from leagues.services.calendar_feed import generate_ics_feed


def get_available_existing_teams(season: Season) -> list[Team]:
    """Return deduplicated existing teams of the same sport not already registered in `season`."""
    current_names = {n.strip().lower() for n in season.teams.values_list('name', flat=True)}
    candidates = (
        Team.objects
        .filter(league__sport=season.league.sport)
        .exclude(season=season)
        .select_related('church', 'captain', 'season')
        .order_by('name', '-season__start_date')
    )
    seen = set()
    result = []
    for t in candidates:
        key = (t.name.strip().lower(), t.church_id)
        if t.name.strip().lower() in current_names or key in seen:
            continue
        seen.add(key)
        result.append(t)
    return result


class SeasonListView(ListView):
    """Lists all seasons within a specific league."""
    model = Season
    template_name = 'leagues/season_list.html'
    context_object_name = 'seasons'

    def get_queryset(self):
        self.league = get_object_or_404(League, id=self.kwargs['league_id'])
        return Season.objects.filter(league=self.league).prefetch_related('teams', 'games')

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['league'] = self.league
        user = self.request.user
        can_manage_league = bool(
            user.is_authenticated and (
                user.is_league_admin
                or user.is_overall_commissioner
                or user.can_manage_league(self.league)
            )
        )
        if user.is_authenticated:
            gender_eligible, gender_block_reason = self.league.check_gender_eligibility(user)
            existing_regs = {
                r.season_id: r
                for r in SeasonRegistration.objects.filter(season__league=self.league, player=user)
            }
        else:
            gender_eligible, gender_block_reason = True, None
            existing_regs = {}

        seasons_modal_data = {}
        for s in context['seasons']:
            reg = existing_regs.get(s.id)
            seasons_modal_data[str(s.id)] = {
                'id': s.id,
                'name': s.name,
                'fee': str(s.registration_fee),
                'register_url': reverse('register_for_season', args=[s.id]),
                'teams': [{'id': t.id, 'name': t.name} for t in sorted(s.teams.all(), key=lambda tm: tm.name.lower())],
                'existing_reg': {
                    'team_id': str(reg.preferred_team_id) if reg and reg.preferred_team_id else '',
                    'skill_level': reg.skill_level if reg else '',
                    'positions': [p.strip() for p in reg.preferred_positions.split(',') if p.strip()] if reg and reg.preferred_positions else [],
                    'notes': reg.notes if reg else '',
                    'waiver_agreed': reg.waiver_agreed if reg else (user.waiver_signed if user.is_authenticated else False),
                },
            }

        context.update({
            'can_manage_league': can_manage_league,
            'gender_eligible': gender_eligible,
            'gender_block_reason': gender_block_reason,
            'position_choices': self.league.get_position_choices(),
            'skill_choices': SeasonRegistration.SKILL_CHOICES,
            'seasons_modal_json': json.dumps(seasons_modal_data),
        })
        return context


class SeasonCreateView(LeagueAdminRequiredMixin, CreateView):
    """Establishes a new season within a league."""
    model = Season
    form_class = SeasonForm
    template_name = 'leagues/create_season.html'

    def form_valid(self, form):
        league = self.get_league()
        season = form.save(commit=False)
        season.league = league
        season.save()
        # Inherit officials from league master pool
        if league.master_officials_pool.exists():
            season.officials_pool.add(*league.master_officials_pool.all())
        messages.success(self.request, f"Season '{season.name}' created successfully.")
        return redirect('season_list', league_id=league.id)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['league'] = self.get_league()
        return context


class SeasonUpdateView(SeasonAdminRequiredMixin, View):
    """Allows league commissioners to edit season dates, fees, roster limits, and status."""

    def get(self, request, season_id: int):
        season = self.get_season()
        form = SeasonForm(instance=season)
        next_url = request.GET.get('next', '')
        return render(request, 'leagues/edit_season.html', {
            'form': form,
            'season': season,
            'league': season.league,
            'next_url': next_url,
        })

    def post(self, request, season_id: int):
        season = self.get_season()
        form = SeasonForm(request.POST, instance=season)
        next_url = request.POST.get('next', '')
        if form.is_valid():
            season = form.save()
            messages.success(request, f"Updated season '{season.name}'.")
            if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}):
                return redirect(next_url)
            return redirect('season_detail', season_id=season.id)

        return render(request, 'leagues/edit_season.html', {
            'form': form,
            'season': season,
            'league': season.league,
            'next_url': next_url,
        })


class ToggleSeasonCurrentView(SeasonAdminRequiredMixin, View):
    """Toggles a season between active (current) and inactive."""

    def post(self, request, season_id: int):
        season = self.get_season()
        season.current = not season.current
        season.save(update_fields=['current'])
        state = "active" if season.current else "inactive"
        messages.success(request, f"Marked '{season.name}' as {state}.")
        next_url = request.POST.get('next', '')
        if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}):
            return redirect(next_url)
        return redirect('season_list', league_id=season.league_id)


class DeleteSeasonView(SeasonAdminRequiredMixin, View):
    """Deletes a season from a league."""

    def post(self, request, season_id: int):
        season = self.get_season()
        league_id = season.league_id
        name = season.name
        season.delete()
        messages.info(request, f"Deleted season '{name}'.")
        return redirect('season_list', league_id=league_id)


class SeasonDetailView(DetailView):
    """Comprehensive season overview showing standings, schedule, playoffs, and registrations."""
    model = Season
    pk_url_kwarg = 'season_id'
    template_name = 'leagues/season_detail.html'
    context_object_name = 'season'

    def get_queryset(self):
        return Season.objects.select_related('league')

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        season = self.object
        standings = season.get_standings()
        games = season.games.select_related('team1', 'team2').all()
        regular_games = [g for g in games if g.game_type == 'regular']
        playoff_games = [g for g in games if g.game_type != 'regular']
        registrations = season.registrations.select_related('player', 'preferred_team').all()
        user_registration = None
        can_manage_league = False
        today = timezone.localdate()
        today_games_count = season.games.filter(date__date=today, status='scheduled').count()

        if self.request.user.is_authenticated:
            user_registration = registrations.filter(player=self.request.user).first()
            can_manage_league = self.request.user.can_manage_league(season.league)

        available_existing_teams = []
        season_teams = []
        rainout_games = []
        league_venues = []
        announcement_form = None
        if can_manage_league or (self.request.user.is_authenticated and self.request.user.is_league_admin):
            available_existing_teams = get_available_existing_teams(season)
            season_teams = list(season.teams.select_related('church', 'captain').order_by('name'))
            rainout_games = list(
                season.games.filter(status__in=['rainout', 'postponed']).select_related('team1', 'team2').order_by('date')
            )
            league_venues = list(season.league.venues.filter(is_active=True).order_by('name'))

        if self.request.user.is_authenticated and self.request.user.can_manage_teams:
            from core.forms import AnnouncementForm
            announcement_form = AnnouncementForm(
                user=self.request.user,
                initial={'league': season.league, 'season': season},
            )

        player_team_map = {}
        team_player_ids_map = {}
        for t in season.teams.prefetch_related('players').all():
            pids = [p.id for p in t.players.all()]
            team_player_ids_map[t.id] = pids
            for pid in pids:
                player_team_map.setdefault(pid, t)

        paid_player_ids = {r.player_id for r in registrations if r.dues_paid}
        open_teams = []
        for row in standings:
            roster_ids = team_player_ids_map.get(row['team'].id, [])
            roster_count = len(roster_ids)
            is_full = roster_count >= season.max_roster_size
            paid_count = sum(1 for pid in roster_ids if pid in paid_player_ids)
            all_players_paid = (
                (roster_count > 0 and paid_count == roster_count)
                or (roster_count == 0 and row['team'].dues_paid)
            )
            row['roster_count'] = roster_count
            row['is_full'] = is_full
            row['paid_count'] = paid_count
            row['all_players_paid'] = all_players_paid
            if not is_full:
                open_teams.append(row['team'])

        registration_rows = []
        for reg in registrations:
            assigned_team = player_team_map.get(reg.player_id)
            needs_team = assigned_team is None
            needs_waiver = not reg.waiver_agreed
            needs_dues = (not reg.dues_paid) and (season.registration_fee > 0)
            needs_action = needs_team or needs_waiver or needs_dues
            registration_rows.append({
                'reg': reg,
                'assigned_team': assigned_team,
                'needs_team': needs_team,
                'needs_waiver': needs_waiver,
                'needs_dues': needs_dues,
                'needs_action': needs_action,
            })
        registration_rows.sort(
            key=lambda r: (not r['needs_action'], r['reg'].player.display_name.lower())
        )
        action_needed_count = sum(1 for r in registration_rows if r['needs_action'])

        context.update({
            'league': season.league,
            'standings': standings,
            'open_teams': open_teams,
            'regular_games': regular_games,
            'playoff_games': playoff_games,
            'registrations': registrations,
            'registration_rows': registration_rows,
            'action_needed_count': action_needed_count,
            'total_registrations_count': len(registration_rows),
            'user_registration': user_registration,
            'can_manage_league': can_manage_league,
            'today': today,
            'today_games_count': today_games_count,
            'available_existing_teams': available_existing_teams,
            'season_teams': season_teams,
            'rainout_games': rainout_games,
            'league_venues': league_venues,
            'announcement_form': announcement_form,
            'default_game_dt': (timezone.now().replace(minute=0, second=0, microsecond=0) + timedelta(days=1)).strftime('%Y-%m-%dT%H:%M'),
        })
        return context


class SeasonCalendarIcsView(View):
    """Subscribable iCalendar feed (.ics) for all games in a season."""

    def get(self, request, season_id: int):
        season = get_object_or_404(Season.objects.select_related('league'), id=season_id)
        games = season.games.select_related('team1', 'team2', 'season__league').order_by('date')
        calendar_title = f"{season.league.name} - {season.name}"
        filename = f"season_{season.id}_calendar.ics"
        ics_body = generate_ics_feed(games, calendar_title)
        response = HttpResponse(ics_body, content_type='text/calendar; charset=utf-8')
        response['Content-Disposition'] = f'attachment; filename="{filename}"'
        return response


class RainoutTodayGamesView(SeasonAdminRequiredMixin, View):
    """1-Click mass weather postponement or makeup-week rollover for all scheduled games today."""

    def post(self, request, season_id: int):
        return self._handle_rainout(request)

    def get(self, request, season_id: int):
        return self._handle_rainout(request)

    def _handle_rainout(self, request):
        season = self.get_season()
        target_date_str = request.GET.get('date') or request.POST.get('date')
        if target_date_str:
            try:
                target_date = datetime.datetime.strptime(target_date_str, '%Y-%m-%d').date()
            except ValueError:
                target_date = timezone.localdate()
        else:
            target_date = timezone.localdate()

        games_today = list(season.games.filter(date__date=target_date, status='scheduled'))
        if not games_today:
            messages.warning(request, f"No scheduled games found on {target_date.strftime('%B %d, %Y')} to postpone.")
            return redirect('season_detail', season_id=season.id)

        action = request.POST.get('action') or request.GET.get('action') or 'reschedule_makeup'
        max_week = season.games.filter(game_type='regular').aggregate(Max('week_number'))['week_number__max'] or 1
        makeup_week = max_week + 1
        count = len(games_today)

        for g in games_today:
            orig_date_str = g.date.strftime('%a %b %d')
            if action == 'postpone_only':
                g.status = 'postponed'
                g.notes = f"Postponed / Weather rainout on {orig_date_str}. {g.notes or ''}".strip()
                g.save(update_fields=['status', 'notes'])
            else:
                weeks_ahead = max(1, makeup_week - (g.week_number or 1))
                g.date = g.date + timedelta(days=7 * weeks_ahead)
                g.week_number = makeup_week
                g.status = 'scheduled'
                g.notes = f"Rescheduled from rainout on {orig_date_str}. {g.notes or ''}".strip()
                g.save(update_fields=['date', 'week_number', 'status', 'notes'])

        if action == 'postpone_only':
            messages.warning(request, f"🌧️ Weather Rainout: {count} game(s) on {target_date.strftime('%b %d')} have been marked Postponed.")
        else:
            messages.success(request, f"🌧️ Weather Rainout: {count} game(s) from {target_date.strftime('%b %d')} have been moved to Makeup Week {makeup_week}!")

        return redirect('season_detail', season_id=season.id)


class RescheduleRainoutsView(SeasonAdminRequiredMixin, View):
    """Batch reschedule assistant for rained out / postponed games."""

    def get(self, request, season_id: int):
        season = self.get_season()
        rainout_games = season.games.filter(status__in=['rainout', 'postponed']).select_related('team1', 'team2').order_by('date')
        return render(request, 'leagues/reschedule_rainouts.html', {
            'season': season,
            'rainout_games': rainout_games,
        })

    def post(self, request, season_id: int):
        season = self.get_season()
        rainout_games = season.games.filter(status__in=['rainout', 'postponed']).select_related('team1', 'team2').order_by('date')
        game_ids = request.POST.getlist('selected_games')
        target_date_str = request.POST.get('target_date')
        target_time_str = request.POST.get('target_time', '18:00')
        interval_minutes = int(request.POST.get('interval_minutes', 60))

        if not target_date_str:
            messages.error(request, "Please choose a target makeup date.")
            return redirect('reschedule_rainouts', season_id=season.id)

        try:
            target_date = datetime.datetime.strptime(target_date_str, '%Y-%m-%d').date()
            time_parts = [int(p) for p in target_time_str.split(':')]
            start_time = datetime.time(time_parts[0], time_parts[1])
        except Exception:
            messages.error(request, "Invalid makeup date or time format.")
            return redirect('reschedule_rainouts', season_id=season.id)

        target_dt = datetime.datetime.combine(target_date, start_time)
        target_tz_dt = timezone.make_aware(target_dt, timezone.get_current_timezone())

        moved_count = 0
        current_slot = target_tz_dt
        for gid in game_ids:
            g = rainout_games.filter(id=gid).first()
            if g:
                g.date = current_slot
                g.status = 'scheduled'
                g.notes = (f"{g.notes or ''}\nRescheduled makeup for {current_slot.strftime('%b %d @ %I:%M %p')}").strip()
                g.save(update_fields=['date', 'status', 'notes'])
                current_slot += timedelta(minutes=interval_minutes)
                moved_count += 1

        messages.success(request, f"✓ Successfully rescheduled {moved_count} game(s) to {target_date.strftime('%A, %b %d, %Y')}.")
        next_url = request.POST.get('next', '')
        if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}):
            return redirect(next_url)
        return redirect('season_detail', season_id=season.id)
