"""
Views for Match Scheduling, Schedule Generation, Matrix Grid, and Playoff Tournament Brackets.
"""

from __future__ import annotations
import datetime
from datetime import timedelta
from typing import Any
from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.generic import View, TemplateView
from leagues.models import Season, Game, Team
from leagues.forms import GameForm, ScheduleGeneratorForm
from leagues.views.mixins import SeasonAdminRequiredMixin
from leagues.views.season_views import get_available_existing_teams
from leagues.services.scheduler import ScheduleGeneratorService, get_us_holidays_in_range
from leagues.services import playoff_engine


class CreateGameView(SeasonAdminRequiredMixin, View):
    """Manually schedules a single matchup with double-booking collision detection."""

    def get(self, request, season_id: int):
        season = self.get_season()
        default_dt = timezone.now().replace(minute=0, second=0, microsecond=0) + timedelta(days=1)
        form = GameForm(
            season=season,
            initial={'date': default_dt.strftime('%Y-%m-%dT%H:%M'), 'location': 'Fellowship Hall Gym'}
        )
        return render(request, 'leagues/create_game.html', {'form': form, 'season': season})

    def post(self, request, season_id: int):
        season = self.get_season()
        form = GameForm(request.POST, season=season)
        next_url = request.POST.get('next', '')
        if form.is_valid():
            game = form.save(commit=False)
            game.season = season
            game.save()
            messages.success(request, f"Game scheduled: {game.team1.name} vs {game.team2.name}.")
            if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}):
                return redirect(next_url)
            return redirect('season_detail', season_id=season.id)

        if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}):
            for field, errs in form.errors.items():
                messages.error(request, f"{field}: {errs[0]}")
            return redirect(next_url)
        return render(request, 'leagues/create_game.html', {'form': form, 'season': season})


class GenerateScheduleView(SeasonAdminRequiredMixin, View):
    """Automated round-robin scheduler with venue chips, holiday detection, and buffer weeks."""

    def _schedule_context(self, season: Season) -> dict[str, Any]:
        league_venues = list(season.league.venues.filter(is_active=True).order_by('name'))
        range_start = season.start_date or timezone.localdate()
        range_end = max(season.end_date or range_start, range_start + timedelta(days=120))
        season_holidays = get_us_holidays_in_range(range_start, range_end)
        return {
            'league_venues': league_venues,
            'season_holidays': season_holidays,
        }

    def get(self, request, season_id: int):
        season = self.get_season()
        teams = list(season.teams.all())
        if len(teams) < 2:
            messages.error(request, "At least 2 teams are required in the season to generate a schedule.")
            return redirect('season_detail', season_id=season.id)

        extra = self._schedule_context(season)
        initial = {'start_date': season.start_date or timezone.localdate()}
        if extra['league_venues']:
            initial['venues'] = '\n'.join(v.name for v in extra['league_venues'])
        form = ScheduleGeneratorForm(initial=initial)
        return render(request, 'leagues/generate_schedule.html', {
            'form': form,
            'season': season,
            'team_count': len(teams),
            'preview_games': None,
            'planned_buffer_summary': None,
            **extra,
        })

    def post(self, request, season_id: int):
        season = self.get_season()
        teams = list(season.teams.all())
        if len(teams) < 2:
            messages.error(request, "At least 2 teams are required in the season to generate a schedule.")
            return redirect('season_detail', season_id=season.id)

        extra = self._schedule_context(season)
        form = ScheduleGeneratorForm(request.POST)
        preview_games = None
        planned_buffer_summary = None

        if form.is_valid():
            start_date = form.cleaned_data['start_date']
            game_days = form.cleaned_data['parsed_game_days']
            time_slots = form.cleaned_data['parsed_time_slots']
            venues = form.cleaned_data['parsed_venues']
            blackout_dates = set(form.cleaned_data['parsed_blackout_dates'])
            for h_str in request.POST.getlist('holiday_blackouts'):
                try:
                    blackout_dates.add(datetime.date.fromisoformat(h_str.strip()))
                except ValueError:
                    pass
            protect_wednesdays = form.cleaned_data.get('protect_wednesdays', False)
            protect_sunday_mornings = form.cleaned_data.get('protect_sunday_mornings', False)
            double_rr = form.cleaned_data.get('double_round_robin', False)
            buffer_weeks_count = form.cleaned_data.get('parsed_buffer_weeks_count', 1)
            buffer_week_override = form.cleaned_data.get('buffer_week_override')
            clear_existing = form.cleaned_data.get('clear_existing_scheduled', True)

            service = ScheduleGeneratorService(
                season=season,
                start_date=start_date,
                game_days=game_days,
                time_slots=time_slots,
                venues=venues,
                blackout_dates=blackout_dates,
                protect_wednesdays=protect_wednesdays,
                protect_sunday_mornings=protect_sunday_mornings,
                double_round_robin=double_rr,
                add_weather_buffer=buffer_weeks_count > 0,
                buffer_weeks_count=buffer_weeks_count,
                buffer_week_override=buffer_week_override,
            )

            action = request.POST.get('action', 'generate')
            if action == 'preview':
                preview_games = service.plan_schedule()
                planned_buffer_summary = getattr(service, 'planned_buffer_summary', None)
                messages.info(request, f"Generated draft schedule preview with {len(preview_games)} matchups. Review below and click 'Save & Publish Schedule' to confirm.")
            else:
                created_count = service.execute_and_save(clear_existing_scheduled=clear_existing)
                messages.success(request, f"Success! {created_count} regular-season games generated and scheduled.")
                return redirect('schedule_grid', season_id=season.id)

        return render(request, 'leagues/generate_schedule.html', {
            'form': form,
            'season': season,
            'team_count': len(teams),
            'preview_games': preview_games,
            'planned_buffer_summary': planned_buffer_summary,
            **extra,
        })


class PlayoffBracketView(View):
    """Visual elimination tournament bracket displaying seeds, matchups, and champion."""

    def get(self, request, season_id: int):
        season = get_object_or_404(Season.objects.select_related('league'), id=season_id)
        standings = season.get_standings()
        semifinals = season.games.filter(game_type='playoff_sf').select_related('team1', 'team2')
        finals = season.games.filter(game_type='playoff_final').select_related('team1', 'team2')
        consolations = season.games.filter(game_type='consolation').select_related('team1', 'team2')
        champion = None
        for f in finals:
            if f.status == 'completed' and f.winner:
                champion = f.winner

        can_manage = request.user.is_authenticated and request.user.can_manage_league(season.league)
        return render(request, 'leagues/playoff_bracket.html', {
            'season': season,
            'standings': standings,
            'semifinals': semifinals,
            'finals': finals,
            'consolations': consolations,
            'champion': champion,
            'can_manage': can_manage,
            'season_teams': list(season.teams.order_by('name')) if can_manage else [],
            'league_venues': list(season.league.venues.filter(is_active=True).order_by('name')) if can_manage else [],
        })


class GeneratePlayoffsView(SeasonAdminRequiredMixin, View):
    """Triggers automated playoff tournament generation from regular season standings."""

    def post(self, request, season_id: int):
        season = self.get_season()
        success, msg = playoff_engine.generate_playoff_bracket(season)
        if success:
            messages.success(request, msg)
        else:
            messages.error(request, msg)
        return redirect('playoff_bracket', season_id=season.id)

    def get(self, request, season_id: int):
        return redirect('playoff_bracket', season_id=season_id)


class AdvancePlayoffsToFinalView(SeasonAdminRequiredMixin, View):
    """Advances semifinal winners into the Championship Final and optional 3rd place match."""

    def post(self, request, season_id: int):
        season = self.get_season()
        if 'include_third_place_present' in request.POST:
            include_third_place = bool(request.POST.get('include_third_place'))
        else:
            include_third_place = True
        success, msg = playoff_engine.advance_semifinals_to_final(
            season, include_third_place=include_third_place
        )
        if success:
            messages.success(request, msg)
        else:
            messages.error(request, msg)
        return redirect('playoff_bracket', season_id=season.id)

    def get(self, request, season_id: int):
        return redirect('playoff_bracket', season_id=season_id)


class EditPlayoffGameView(SeasonAdminRequiredMixin, View):
    """Allows commissioners to update participants, date/time, or location of a playoff matchup."""

    def post(self, request, season_id: int, game_id: int):
        season = self.get_season()
        game = get_object_or_404(
            Game, id=game_id, season=season, game_type__in=['playoff_qf', 'playoff_sf', 'playoff_final', 'consolation']
        )
        team1_id = request.POST.get('team1_id')
        team2_id = request.POST.get('team2_id')
        date_str = (request.POST.get('date') or '').strip()
        location = (request.POST.get('location') or '').strip()

        if team1_id and team2_id:
            if team1_id == team2_id:
                messages.error(request, "Home and Away teams cannot be the same.")
                return redirect('playoff_bracket', season_id=season.id)
            game.team1 = get_object_or_404(Team, id=team1_id, season=season)
            game.team2 = get_object_or_404(Team, id=team2_id, season=season)

        if date_str:
            try:
                parsed = datetime.datetime.strptime(date_str, '%Y-%m-%dT%H:%M')
                game.date = timezone.make_aware(parsed) if timezone.is_naive(parsed) else parsed
            except ValueError:
                messages.error(request, "Invalid date/time format.")
                return redirect('playoff_bracket', season_id=season.id)

        if location:
            game.location = location
            venue_obj = season.league.venues.filter(name__iexact=location).first()
            game.venue = venue_obj

        game.save(update_fields=['team1', 'team2', 'date', 'location', 'venue'])
        messages.success(request, f"Updated playoff matchup: {game.team1.name} vs {game.team2.name}.")
        return redirect('playoff_bracket', season_id=season.id)


class ScheduleGridView(View):
    """Weekly master matrix grid with drag/swap capabilities and quick rainout triggers."""

    def get(self, request, season_id: int):
        season = get_object_or_404(Season.objects.select_related('league'), id=season_id)
        can_manage = request.user.is_authenticated and request.user.can_manage_league(season.league)
        games = season.games.select_related('team1', 'team2').order_by('week_number', 'date', 'location')

        weeks_dict = {}
        for g in games:
            w = g.week_number or 1
            if w not in weeks_dict:
                weeks_dict[w] = []
            weeks_dict[w].append(g)

        weeks = sorted(weeks_dict.items(), key=lambda x: x[0])
        today = timezone.localdate()
        today_games_count = season.games.filter(date__date=today, status='scheduled').count()

        return render(request, 'leagues/schedule_grid.html', {
            'season': season,
            'weeks': weeks,
            'has_games': bool(weeks),
            'can_manage': can_manage,
            'today': today,
            'today_games_count': today_games_count,
            'available_existing_teams': get_available_existing_teams(season) if can_manage else [],
            'league_venues': list(season.league.venues.filter(is_active=True).order_by('name')) if can_manage else [],
        })


class SwapGameSlotsView(SeasonAdminRequiredMixin, View):
    """Swaps date, time, court, and week numbers between two games."""

    def post(self, request, season_id: int):
        season = self.get_season()
        game1_id = request.POST.get('game1_id')
        game2_id = request.POST.get('game2_id')

        g1 = get_object_or_404(Game, id=game1_id, season=season)
        g2 = get_object_or_404(Game, id=game2_id, season=season)

        g1.date, g2.date = g2.date, g1.date
        g1.location, g2.location = g2.location, g1.location
        g1.week_number, g2.week_number = g2.week_number, g1.week_number

        g1.save(update_fields=['date', 'location', 'week_number'])
        g2.save(update_fields=['date', 'location', 'week_number'])

        messages.success(request, f"Successfully swapped slots between '{g1.team1.name} vs {g1.team2.name}' and '{g2.team1.name} vs {g2.team2.name}'.")
        return redirect('schedule_grid', season_id=season.id)
