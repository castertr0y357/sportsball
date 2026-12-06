"""
Views for Game detail, manual score/stat entry, player attendance RSVP,
and interactive lineup & rotation builder.
"""

from __future__ import annotations
from datetime import timedelta
import json
from typing import Any
from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.db import transaction
from django.db.models import Max, Q
from django.http import HttpResponse, JsonResponse, HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.generic import View, DetailView
from leagues.models import Game, Team, GameLineupEntry, GameRSVP
from leagues.forms import GameScoreForm
from stats.models import PlayerGameStat, SPORT_DEFAULT_CATEGORIES
from stats.forms import PlayerGameStatForm
from core.models import SystemSetting
from core.services.notifications import send_discord_notification
from leagues.services.calendar_feed import generate_ics_feed
from users.models import CustomUser


def _build_team_lineup_panel(game: Game, team: Team, league_obj) -> dict[str, Any]:
    """Deduplicate lineup entries, attach RSVP/eligibility/walk-up info, and compute active batting spots."""
    entries = list(
        game.lineup_entries.filter(team=team)
        .select_related('player', 'player__active_walkup_track')
        .order_by('batting_order', 'id')
    )
    seen_player_ids = set()
    deduped = []
    duplicate_ids = []
    for e in entries:
        if e.player_id is None:
            deduped.append(e)
        elif e.player_id in seen_player_ids:
            duplicate_ids.append(e.id)
        else:
            seen_player_ids.add(e.player_id)
            deduped.append(e)
    if duplicate_ids:
        GameLineupEntry.objects.filter(id__in=duplicate_ids).delete()

    rsvps = {r.player_id: r for r in game.rsvps.filter(player__in=team.players.all())}
    spot_counter = 0
    active_player_count = 0
    for e in deduped:
        if e.player_id is None:
            e.rsvp = None
            e.rsvp_response = 'yes'
            e.is_eligible = True
            e.ineligibility_reason = ''
        else:
            rsvp_obj = rsvps.get(e.player_id)
            e.rsvp = rsvp_obj
            e.rsvp_response = rsvp_obj.response if rsvp_obj else 'pending'
            eligible, inelig_reason = e.player.is_eligible_to_play(league_obj)
            e.is_eligible = eligible
            e.ineligibility_reason = inelig_reason
            if not eligible:
                e.is_present = False
        if e.is_present and e.is_eligible and e.rsvp_response != 'no':
            spot_counter += 1
            e.effective_spot = spot_counter
            if e.player_id is not None and not e.is_automatic_out:
                active_player_count += 1
        else:
            e.effective_spot = None

    min_players = league_obj.min_players_to_play if (league_obj and league_obj.min_players_to_play) else 8
    return {
        'team': team,
        'entries': deduped,
        'rsvp_summary': game.get_team_rsvp_summary(team),
        'has_saved_default': bool(team.default_lineup and team.default_lineup.get('entries')),
        'active_count': spot_counter,
        'active_player_count': active_player_count,
        'min_players': min_players,
        'below_min_players': active_player_count < min_players,
    }


def _build_team_box_score(game: Game, team: Team, box_score_columns: list[dict[str, str]], player_stats) -> list[dict[str, Any]]:
    """Build read-only completed-game box score rows from the team's lineup and recorded stats."""
    stat_totals: dict[tuple[int, str], int] = {}
    extra_players: dict[int, Any] = {}
    for st in player_stats:
        if st.team_id != team.id:
            continue
        key = (st.player_id, st.category)
        stat_totals[key] = stat_totals.get(key, 0) + (st.value or 0)
        extra_players.setdefault(st.player_id, st.player)

    entries = list(
        game.lineup_entries.filter(team=team)
        .select_related('player')
        .order_by('batting_order', 'id')
    )
    rows: list[dict[str, Any]] = []
    seen_player_ids: set[int] = set()
    spot_num = 0
    for entry in entries:
        if entry.is_automatic_out or not entry.player_id or entry.player_id in seen_player_ids:
            continue
        seen_player_ids.add(entry.player_id)
        spot_num += 1
        rows.append({
            'spot': spot_num,
            'player': entry.player,
            'position': entry.field_position or '—',
            'metric_values': [stat_totals.get((entry.player_id, col['name']), 0) for col in box_score_columns],
        })

    for pid, player_obj in extra_players.items():
        if pid in seen_player_ids:
            continue
        seen_player_ids.add(pid)
        spot_num += 1
        rows.append({
            'spot': spot_num,
            'player': player_obj,
            'position': '—',
            'metric_values': [stat_totals.get((pid, col['name']), 0) for col in box_score_columns],
        })

    return rows


class GameDetailView(DetailView):
    """Detailed game overview with live score status, RSVP dashboard, and player stats."""
    model = Game
    pk_url_kwarg = 'game_id'
    template_name = 'leagues/game_detail.html'
    context_object_name = 'game'

    def get_queryset(self):
        return Game.objects.select_related('season__league', 'team1__church', 'team2__church', 'current_batter')

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        game = self.object
        player_stats = game.player_stats.select_related('player', 'team').all()
        sport = game.season.league.sport if game.season_id else 'basketball'
        suggested_categories = [name for name, _abbr in SPORT_DEFAULT_CATEGORIES.get(sport, SPORT_DEFAULT_CATEGORIES['other'])]

        user = self.request.user
        can_score = user.is_authenticated and user.can_score_game(game)
        score_form = GameScoreForm(instance=game) if can_score else None
        stat_form = PlayerGameStatForm(game=game) if can_score else None

        user_rsvp = None
        is_rostered = False
        user_team = None
        can_manage_team1_lineup = False
        can_manage_team2_lineup = False

        if user.is_authenticated:
            user_rsvp = game.get_player_rsvp(user)
            if game.team1.players.filter(id=user.id).exists():
                is_rostered = True
                user_team = game.team1
            elif game.team2.players.filter(id=user.id).exists():
                is_rostered = True
                user_team = game.team2

            can_manage_team1_lineup = (
                user == game.team1.captain or
                user.can_manage_church(game.team1.church) or
                user.can_manage_league(game.season.league) or
                user.is_overall_commissioner
            )
            can_manage_team2_lineup = (
                user == game.team2.captain or
                user.can_manage_church(game.team2.church) or
                user.can_manage_league(game.season.league) or
                user.is_overall_commissioner
            )

        team1_rsvp_summary = game.get_team_rsvp_summary(game.team1)
        team2_rsvp_summary = game.get_team_rsvp_summary(game.team2)

        is_commish = user.is_authenticated and (
            user.is_overall_commissioner or (game.season and game.season.league and user.can_manage_league(game.season.league))
        )
        assigned_official_ids = game.get_assigned_official_user_ids()
        is_assigned_official = user.is_authenticated and (user.id in assigned_official_ids)
        official_score_locked = (
            game.score_confirmed and
            game.score_submitted_by_id in assigned_official_ids and
            not (is_commish or is_assigned_official)
        )

        can_confirm_score = False
        can_dispute_score = False
        if user.is_authenticated and can_score and game.status == 'pending_confirmation':
            if is_commish or user != game.score_submitted_by:
                can_confirm_score = True
                can_dispute_score = True

        league_obj = game.season.league if (game.season and game.season.league) else None
        is_live_or_final = game.status in ('in_progress', 'pending_confirmation', 'completed', 'disputed')
        can_view_team1_lineup = (
            is_live_or_final or can_manage_team1_lineup or is_assigned_official or is_commish or (user_team == game.team1)
        )
        can_view_team2_lineup = (
            is_live_or_final or can_manage_team2_lineup or is_assigned_official or is_commish or (user_team == game.team2)
        )

        team1_lineup = None
        team2_lineup = None
        if can_view_team1_lineup or can_view_team2_lineup:
            game.ensure_lineups_initialized()
            if can_view_team1_lineup:
                team1_lineup = _build_team_lineup_panel(game, game.team1, league_obj)
            if can_view_team2_lineup:
                team2_lineup = _build_team_lineup_panel(game, game.team2, league_obj)

        _sport, available_positions, _periods = GameLineupBuilderView._get_sport_configuration(None, game)
        default_lineup_tab = 'team2' if (not can_view_team1_lineup and can_view_team2_lineup) else 'team1'

        is_completed = (game.status == 'completed')
        box_score_columns: list[dict[str, str]] = []
        seen_box_cols: set[str] = set()
        for cat_name, abbr in SPORT_DEFAULT_CATEGORIES.get(sport, SPORT_DEFAULT_CATEGORIES['other']):
            box_score_columns.append({'name': cat_name, 'abbr': abbr})
            seen_box_cols.add(cat_name)
        extra_stat_cats = sorted(
            {
                cat for cat in game.player_stats.order_by().values_list('category', flat=True).distinct()
                if cat and cat not in seen_box_cols
            }
        )
        for cat_name in extra_stat_cats:
            box_score_columns.append({'name': cat_name, 'abbr': cat_name})
            seen_box_cols.add(cat_name)

        team1_box_score = _build_team_box_score(game, game.team1, box_score_columns, player_stats) if is_completed else []
        team2_box_score = _build_team_box_score(game, game.team2, box_score_columns, player_stats) if is_completed else []

        is_team1_coach = user.is_authenticated and (game.team1.captain_id == user.id)
        is_team2_coach = user.is_authenticated and (game.team2.captain_id == user.id)
        is_participating_coach = is_team1_coach or is_team2_coach

        if is_assigned_official or is_commish:
            rateable_teams = [game.team1, game.team2]
        elif is_team1_coach and not is_team2_coach:
            rateable_teams = [game.team2]
        elif is_team2_coach and not is_team1_coach:
            rateable_teams = [game.team1]
        elif is_team1_coach and is_team2_coach:
            rateable_teams = [game.team1, game.team2]
        else:
            rateable_teams = []

        can_rate_sportsmanship = (game.status in ('completed', 'pending_confirmation')) and bool(rateable_teams)
        existing_user_ratings = (
            {r.rated_team_id: r for r in game.sportsmanship_ratings.filter(evaluator=user)}
            if can_rate_sportsmanship else {}
        )
        unrated_teams = [t for t in rateable_teams if t.id not in existing_user_ratings]
        has_rated_all_eligible = can_rate_sportsmanship and (len(unrated_teams) == 0)
        should_prompt_sportsmanship = (
            (game.status == 'completed')
            and (is_participating_coach or is_assigned_official)
            and bool(unrated_teams)
        )
        default_rate_team = unrated_teams[0] if unrated_teams else (rateable_teams[0] if rateable_teams else None)
        default_existing_rating = existing_user_ratings.get(default_rate_team.id) if default_rate_team else None
        existing_user_ratings_map = {
            str(tid): {
                'score': r.score,
                'respect': r.respect_for_officials,
                'bench': r.bench_conduct,
                'notes': r.notes or '',
            }
            for tid, r in existing_user_ratings.items()
        }

        anchor = game.score_submitted_at or game.date
        window_hours = getattr(SystemSetting.get_settings(), 'dispute_window_hours', 48) or 48
        within_dispute_window = is_commish or not anchor or ((timezone.now() - anchor) <= timedelta(hours=window_hours))
        can_file_dispute = (
            user.is_authenticated
            and (game.status in ('completed', 'pending_confirmation'))
            and (is_commish or is_assigned_official or is_participating_coach or can_score)
            and within_dispute_window
        )
        can_note_protest = (
            user.is_authenticated
            and (game.status in ('scheduled', 'in_progress'))
            and (is_commish or is_assigned_official or is_participating_coach or can_score)
        )
        can_add_official_statement = (
            user.is_authenticated
            and (is_commish or is_assigned_official)
            and (game.status == 'disputed' or (game.played_under_protest and not game.protest_resolved))
        )
        if is_commish or is_assigned_official:
            protest_team_choices = [game.team1, game.team2]
        elif is_team1_coach and not is_team2_coach:
            protest_team_choices = [game.team1]
        elif is_team2_coach and not is_team1_coach:
            protest_team_choices = [game.team2]
        else:
            protest_team_choices = [game.team1, game.team2]

        context.update({
            'player_stats': player_stats,
            'score_form': score_form,
            'stat_form': stat_form,
            'suggested_categories': suggested_categories,
            'can_score': can_score,
            'is_completed': is_completed,
            'box_score_columns': box_score_columns,
            'team1_box_score': team1_box_score,
            'team2_box_score': team2_box_score,
            'user_rsvp': user_rsvp,
            'is_rostered': is_rostered,
            'user_team': user_team,
            'can_manage_team1_lineup': can_manage_team1_lineup,
            'can_manage_team2_lineup': can_manage_team2_lineup,
            'can_view_team1_lineup': can_view_team1_lineup,
            'can_view_team2_lineup': can_view_team2_lineup,
            'team1_lineup': team1_lineup,
            'team2_lineup': team2_lineup,
            'default_lineup_tab': default_lineup_tab,
            'available_positions': available_positions,
            'team1_rsvp_summary': team1_rsvp_summary,
            'team2_rsvp_summary': team2_rsvp_summary,
            'can_confirm_score': can_confirm_score,
            'can_dispute_score': can_dispute_score,
            'is_commissioner': is_commish,
            'is_assigned_official': is_assigned_official,
            'official_score_locked': official_score_locked,
            'can_file_dispute': can_file_dispute,
            'can_note_protest': can_note_protest,
            'can_add_official_statement': can_add_official_statement,
            'dispute_category_choices': Game.DISPUTE_CATEGORY_CHOICES,
            'protest_team_choices': protest_team_choices,
            'can_rate_sportsmanship': can_rate_sportsmanship,
            'rateable_teams': rateable_teams,
            'unrated_teams': unrated_teams,
            'has_rated_all_eligible': has_rated_all_eligible,
            'should_prompt_sportsmanship': should_prompt_sportsmanship,
            'default_rate_team': default_rate_team,
            'default_existing_rating': default_existing_rating,
            'existing_user_ratings_json': json.dumps(existing_user_ratings_map),
            'league_venues': (
                list(self.object.season.league.venues.filter(is_active=True).order_by('name'))
                if is_commish and self.object.season_id else []
            ),
        })
        return context


class RecordGameScoreView(LoginRequiredMixin, View):
    """Submits or updates final scores and moves game into pending_confirmation or completed."""

    def get(self, request, game_id: int):
        return redirect('game_detail', game_id=game_id)

    @transaction.atomic
    def post(self, request, game_id: int):
        game = get_object_or_404(Game.objects.select_related('season__league', 'team1__church', 'team2__church'), id=game_id)
        if not request.user.can_score_game(game):
            messages.error(request, "You do not have permission to record game scores for this match.")
            return redirect('game_detail', game_id=game.id)

        assigned_official_ids = game.get_assigned_official_user_ids()
        is_assigned_official = request.user.id in assigned_official_ids
        is_commish = request.user.is_overall_commissioner or (game.season and game.season.league and request.user.can_manage_league(game.season.league))

        if game.score_confirmed and game.score_submitted_by_id in assigned_official_ids and not (is_assigned_official or is_commish):
            messages.error(request, "This game was finalized by the official referee. To request a correction, please contact your league commissioner.")
            return redirect('game_detail', game_id=game.id)

        form = GameScoreForm(request.POST, instance=game)
        if form.is_valid():
            new_status = form.cleaned_data.get('status')
            t1_score = form.cleaned_data.get('team1_score', 0)
            t2_score = form.cleaned_data.get('team2_score', 0)

            if new_status == 'completed':
                game.submit_score(request.user, t1_score, t2_score)
                game.notes = form.cleaned_data.get('notes', game.notes)
                game.save()

                if game.status == 'completed':
                    messages.success(
                        request,
                        f"✓ Official score verified: {game.team1.name} {game.team1_score} - {game.team2_score} {game.team2.name}."
                    )
                else:
                    messages.info(
                        request,
                        f"Reported score: {game.team1.name} {game.team1_score} - {game.team2_score} {game.team2.name}. Sent to opposing coach for 1-tap confirmation."
                    )
                    if game.season and game.season.league and game.season.league.discord_webhook_url:
                        send_discord_notification(
                            game.season.league.discord_webhook_url,
                            f"📋 Score Reported: {game.team1.name} {game.team1_score} - {game.team2_score} {game.team2.name} ({game.season.league.name}). Awaiting opponent confirmation."
                        )
            else:
                updated_game = form.save()
                messages.success(
                    request,
                    f"Updated game: {updated_game.team1.name} vs {updated_game.team2.name} ({updated_game.get_status_display()})"
                )

        return redirect('game_detail', game_id=game.id)


class AddGameStatView(LoginRequiredMixin, View):
    """Adds individual player stats (e.g. Hits, Goals, Points, Fouls)."""

    def post(self, request, game_id: int):
        game = get_object_or_404(Game.objects.select_related('season__league', 'team1__church', 'team2__church'), id=game_id)
        if not request.user.can_score_game(game):
            messages.error(request, "You do not have permission to record player stats for this match.")
            return redirect('game_detail', game_id=game.id)

        form = PlayerGameStatForm(request.POST, game=game)
        if form.is_valid():
            player = form.cleaned_data['player']
            team = form.cleaned_data['team']
            category = form.cleaned_data['category']
            value = form.cleaned_data['value']
            if not team:
                if game.team1.players.filter(id=player.id).exists():
                    team = game.team1
                elif game.team2.players.filter(id=player.id).exists():
                    team = game.team2

            PlayerGameStat.objects.update_or_create(
                player=player,
                game=game,
                category=category,
                defaults={'team': team, 'value': value}
            )
            messages.success(request, f"Recorded {category}: {value} for {player.display_name}.")

        return redirect('game_detail', game_id=game.id)


class GameRSVPView(LoginRequiredMixin, View):
    """1-Tap Attendance RSVP endpoint for players on team rosters."""

    def post(self, request, game_id: int):
        game = get_object_or_404(Game.objects.select_related('team1', 'team2', 'season'), id=game_id)
        user = request.user

        team = None
        if game.team1.players.filter(id=user.id).exists():
            team = game.team1
        elif game.team2.players.filter(id=user.id).exists():
            team = game.team2
        else:
            if not (user.is_overall_commissioner or user.can_manage_church(game.team1.church) or user.can_manage_church(game.team2.church)):
                return JsonResponse({'error': 'You are not on the roster for either team in this game.'}, status=403)

        try:
            payload = json.loads(request.body.decode('utf-8')) if request.body else request.POST
        except json.JSONDecodeError:
            payload = request.POST

        response_val = str(payload.get('response', '')).strip().lower()
        if response_val not in ('yes', 'no', 'maybe'):
            return JsonResponse({'error': 'Invalid response (must be yes, no, or maybe)'}, status=400)

        notes = str(payload.get('notes', '')).strip()[:150]

        rsvp, _created = GameRSVP.objects.update_or_create(
            game=game,
            player=user,
            defaults={'response': response_val, 'notes': notes}
        )

        if team:
            entry = game.lineup_entries.filter(team=team, player=user).first()
            if entry:
                entry.is_present = (response_val != 'no')
                entry.save(update_fields=['is_present'])
            game.sync_shorthanded_automatic_outs()

        team_summary = game.get_team_rsvp_summary(team) if team else {}
        return JsonResponse({
            'success': True,
            'response': response_val,
            'response_display': rsvp.get_response_display(),
            'team_summary': team_summary,
            'team_id': team.id if team else None,
            'player_id': user.id,
        })


def _save_lineup_order_atomically(entries: list[GameLineupEntry], fields: list[str]) -> None:
    """Safely persist reordered GameLineupEntry rows without colliding on unique batting_order."""
    if not entries:
        return
    with transaction.atomic():
        target_orders = []
        used_orders = set()
        for idx, entry in enumerate(entries, start=1):
            order_val = entry.batting_order or idx
            while order_val in used_orders:
                order_val += 1
            used_orders.add(order_val)
            target_orders.append(order_val)
            entry.batting_order = 100000 + entry.id
        GameLineupEntry.objects.bulk_update(entries, ['batting_order'])
        for entry, target_order in zip(entries, target_orders):
            entry.batting_order = target_order
        GameLineupEntry.objects.bulk_update(entries, fields)


class GameLineupBuilderView(LoginRequiredMixin, View):
    """Coaches' lineup builder, defensive rotation manager, and RSVP integration."""

    def get(self, request, game_id: int, team_id: int):
        res = self._get_game_and_team(request, game_id, team_id)
        if isinstance(res, HttpResponse):
            return res
        game, team = res
        context = self._build_context(game, team)
        return render(request, 'leagues/lineup_builder.html', context)

    def post(self, request, game_id: int, team_id: int):
        res = self._get_game_and_team(request, game_id, team_id)
        if isinstance(res, HttpResponse):
            return res
        game, team = res
        action = request.POST.get('action', 'save_lineup')
        sport, available_positions, periods = self._get_sport_configuration(game)

        if action == 'autofill_rsvps':
            rsvps = {r.player_id: r.response for r in game.rsvps.filter(player__in=team.players.all())}
            entries = list(game.lineup_entries.filter(team=team).select_related('player'))

            def sort_key(e):
                resp = rsvps.get(e.player_id, 'pending')
                if resp == 'yes':
                    return (0, e.batting_order)
                elif resp in ('maybe', 'pending'):
                    return (1, e.batting_order)
                else:
                    return (2, e.batting_order)

            entries.sort(key=sort_key)
            for new_idx, entry in enumerate(entries, start=1):
                resp = rsvps.get(entry.player_id, 'pending')
                entry.batting_order = new_idx
                entry.is_present = (resp != 'no')
            _save_lineup_order_atomically(entries, ['batting_order', 'is_present'])

            messages.success(request, f"⚡ Lineup auto-sorted for {team.name} based on confirmed player RSVPs!")

        elif action == 'drop_unconfirmed':
            rsvps = {r.player_id: r.response for r in game.rsvps.filter(player__in=team.players.all())}
            entries = list(game.lineup_entries.filter(team=team).select_related('player').order_by('batting_order', 'id'))
            entries.sort(key=lambda e: (0 if rsvps.get(e.player_id) == 'yes' else 1, e.batting_order))
            for new_idx, entry in enumerate(entries, start=1):
                resp = rsvps.get(entry.player_id, 'pending')
                entry.batting_order = new_idx
                entry.is_present = (resp == 'yes')
            _save_lineup_order_atomically(entries, ['batting_order', 'is_present'])
            game.sync_shorthanded_automatic_outs()
            messages.success(request, f"Dropped unconfirmed players from {team.name}'s active batting order.")

        elif action == 'copy_previous_lineup':
            prev_game = Game.objects.filter(
                Q(team1=team) | Q(team2=team),
                season=game.season
            ).exclude(id=game.id).filter(date__lt=game.date).order_by('-date').first()
            if not prev_game:
                prev_game = Game.objects.filter(
                    Q(team1=team) | Q(team2=team),
                    season=game.season
                ).exclude(id=game.id).order_by('-date').first()

            if prev_game:
                prev_entries = {e.player_id: e for e in prev_game.lineup_entries.filter(team=team)}
                current_entries = list(game.lineup_entries.filter(team=team))
                copied_count = 0
                for ce in current_entries:
                    if ce.player_id in prev_entries:
                        pe = prev_entries[ce.player_id]
                        ce.batting_order = pe.batting_order
                        ce.field_position = pe.field_position
                        ce.position_rotations = pe.position_rotations
                        ce.is_present = pe.is_present
                        ce.save(update_fields=['batting_order', 'field_position', 'position_rotations', 'is_present'])
                        copied_count += 1
                messages.success(request, f"⚡ Copied lineup & rotations from game on {prev_game.date.strftime('%b %d')} for {copied_count} players!")
            else:
                messages.warning(request, "No previous game found to copy lineup from.")

        elif action == 'save_as_default':
            current_entries = list(game.lineup_entries.filter(team=team).select_related('player'))
            template_data = []
            for e in current_entries:
                template_data.append({
                    'player_id': e.player_id,
                    'batting_order': e.batting_order,
                    'field_position': e.field_position,
                    'position_rotations': e.position_rotations,
                    'is_present': e.is_present,
                })
            team.default_lineup = {'entries': template_data}
            team.save(update_fields=['default_lineup'])
            messages.success(request, f"💾 Saved current lineup as the Master Depth Chart / Template for {team.name}!")

        elif action == 'load_default_lineup':
            if team.default_lineup and 'entries' in team.default_lineup:
                template_map = {item['player_id']: item for item in team.default_lineup['entries']}
                current_entries = list(game.lineup_entries.filter(team=team))
                applied = 0
                for ce in current_entries:
                    if ce.player_id in template_map:
                        item = template_map[ce.player_id]
                        ce.batting_order = item.get('batting_order', ce.batting_order)
                        ce.field_position = item.get('field_position', ce.field_position)
                        ce.position_rotations = item.get('position_rotations', ce.position_rotations)
                        ce.is_present = item.get('is_present', True)
                        ce.save(update_fields=['batting_order', 'field_position', 'position_rotations', 'is_present'])
                        applied += 1
                messages.success(request, f"Applied Master Lineup Template for {applied} players!")
            else:
                messages.warning(request, "No Master Lineup Template has been saved yet.")

        elif action == 'add_emergency_sub':
            league_obj = game.season.league if (game.season and game.season.league) else None
            if not (league_obj and league_obj.allow_emergency_subs):
                messages.error(request, "Emergency substitutes are not permitted in this league.")
            elif game.game_type != 'regular':
                messages.error(request, "Emergency substitutes are strictly prohibited in playoff tournament games.")
            else:
                sub_user_id = request.POST.get('sub_user_id')
                consent_confirmed = bool(request.POST.get('consent_confirmed'))
                if not consent_confirmed:
                    messages.warning(request, "You must certify that the opposing team's coach agreed to this emergency pickup player.")
                else:
                    sub_player = get_object_or_404(CustomUser, id=sub_user_id)
                    if not game.lineup_entries.filter(team=team, player=sub_player).exists():
                        max_order = game.lineup_entries.filter(team=team).aggregate(Max('batting_order'))['batting_order__max'] or 0
                        GameLineupEntry.objects.create(
                            game=game,
                            team=team,
                            player=sub_player,
                            batting_order=max_order + 1,
                            field_position='EH',
                            is_present=True,
                            is_emergency_sub=True,
                            sub_consented_by_opponent=True
                        )
                        messages.success(request, f"Added emergency substitute {sub_player.display_name} with opposing coach consent.")

        elif action == 'save_lineup':
            entries = list(game.lineup_entries.filter(team=team).select_related('player'))
            league_obj = game.season.league if (game.season and game.season.league) else None
            for entry in entries:
                order_val = request.POST.get(f'order_{entry.id}')
                pos_val = request.POST.get(f'position_{entry.id}', '').strip()
                present_val = bool(request.POST.get(f'present_{entry.id}'))
                rsvp_val = request.POST.get(f'rsvp_{entry.id}')

                if rsvp_val in ('yes', 'no', 'maybe'):
                    GameRSVP.objects.update_or_create(
                        game=game,
                        player=entry.player,
                        defaults={'response': rsvp_val},
                    )
                    if rsvp_val == 'no':
                        present_val = False
                elif rsvp_val == 'pending':
                    GameRSVP.objects.filter(game=game, player=entry.player).delete()

                rotations = {}
                for period_idx in range(1, len(periods) + 1):
                    p_val = request.POST.get(f'rotation_{entry.id}_{period_idx}', '').strip()
                    if p_val:
                        rotations[str(period_idx)] = p_val

                if order_val and order_val.isdigit():
                    entry.batting_order = int(order_val)
                entry.field_position = pos_val
                if rotations:
                    entry.position_rotations = rotations
                eligible, _ = entry.player.is_eligible_to_play(league_obj)
                entry.is_present = (present_val and eligible)

            entries.sort(key=lambda e: (e.batting_order, e.id))
            _save_lineup_order_atomically(entries, ['batting_order', 'field_position', 'position_rotations', 'is_present'])
            game.sync_shorthanded_automatic_outs()
            messages.success(request, f"Saved batting order and positions for {team.name}!")

        next_url = request.POST.get('next', '')
        if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}):
            return redirect(next_url)
        return redirect('game_lineup_builder', game_id=game.id, team_id=team.id)

    def _get_game_and_team(self, request, game_id, team_id):
        game = get_object_or_404(Game.objects.select_related('season__league', 'team1__church', 'team2__church'), id=game_id)
        team = get_object_or_404(Team.objects.select_related('church', 'captain', 'season__league'), id=team_id)
        if team not in (game.team1, game.team2):
            messages.error(request, f"{team.name} is not participating in this game.")
            return redirect('game_detail', game_id=game.id)
        if not request.user.can_manage_team(team):
            messages.error(request, f"You do not have permission to manage the lineup for {team.name}.")
            return redirect('game_detail', game_id=game.id)
        game.ensure_lineups_initialized()
        return game, team

    def _get_sport_configuration(self, game):
        sport = game.season.league.sport if (game.season and game.season.league) else 'softball'
        if sport in ('softball', 'baseball'):
            available_positions = ['P', 'C', '1B', '2B', '3B', 'SS', 'LF', 'CF', 'RF', 'Rover', 'EH', 'Bench']
            periods = [f"Inning {i}" for i in range(1, 8)]
        elif sport == 'basketball':
            available_positions = ['PG', 'SG', 'SF', 'PF', 'C', '6th Man', 'Bench']
            periods = [f"Quarter {i}" for i in range(1, 5)]
        elif sport in ('flag_football', 'soccer'):
            available_positions = ['QB', 'WR', 'RB', 'C', 'DB', 'LB', 'Bench'] if sport == 'flag_football' else ['FWD', 'MID', 'DEF', 'GK', 'Bench']
            periods = ['1st Half', '2nd Half']
        else:
            available_positions = ['Pos 1', 'Pos 2', 'Pos 3', 'Pos 4', 'Pos 5', 'Bench']
            periods = ['Set 1', 'Set 2', 'Set 3']
        return sport, available_positions, periods

    def _build_context(self, game, team):
        sport, available_positions, periods = self._get_sport_configuration(game)
        entries = list(game.lineup_entries.filter(team=team).select_related('player').order_by('batting_order', 'id'))
        rsvps = {r.player_id: r for r in game.rsvps.filter(player__in=team.players.all())}
        is_playoff = (game.game_type == 'playoff')
        league_obj = game.season.league if (game.season and game.season.league) else None

        for e in entries:
            e.rsvp = rsvps.get(e.player_id)
            e.rotation_dict = e.position_rotations or {}
            eligible, inelig_reason = e.player.is_eligible_to_play(league_obj)
            e.is_eligible = eligible
            e.ineligibility_reason = inelig_reason
            if not eligible:
                e.is_present = False
            if is_playoff:
                reg_appearances = GameLineupEntry.objects.filter(
                    player_id=e.player_id,
                    game__season=game.season,
                    game__game_type='regular',
                    is_present=True
                ).count()
                e.reg_appearances = reg_appearances
                e.is_playoff_eligible = (reg_appearances >= 2)
            else:
                e.reg_appearances = 0
                e.is_playoff_eligible = True

        present_entries = [e for e in entries if e.is_present]
        consecutive_male_pairs = []
        male_count = sum(1 for e in present_entries if getattr(e.player, 'gender', '') == 'M')
        female_count = sum(1 for e in present_entries if getattr(e.player, 'gender', '') == 'F')

        for i in range(len(present_entries) - 1):
            g1 = getattr(present_entries[i].player, 'gender', '')
            g2 = getattr(present_entries[i+1].player, 'gender', '')
            if g1 == 'M' and g2 == 'M':
                consecutive_male_pairs.append((present_entries[i].batting_order, present_entries[i+1].batting_order))

        coed_status = {
            'male_count': male_count,
            'female_count': female_count,
            'has_gender_data': bool(male_count or female_count),
            'is_alternating': len(consecutive_male_pairs) == 0,
            'consecutive_male_pairs': consecutive_male_pairs,
        }

        num_periods = len(periods)
        for e in entries:
            rotations = e.position_rotations or {}
            fielding_innings = 0
            bench_innings = 0
            if not e.is_present:
                bench_innings = num_periods
            else:
                if rotations:
                    for p_idx in range(1, num_periods + 1):
                        pos = rotations.get(str(p_idx), e.field_position)
                        if pos in ('Bench', '-', '', None):
                            bench_innings += 1
                        else:
                            fielding_innings += 1
                else:
                    if e.field_position in ('Bench', '-', '', None):
                        bench_innings = num_periods
                    else:
                        fielding_innings = num_periods
            e.fielding_innings = fielding_innings
            e.bench_innings = bench_innings

        rsvp_summary = game.get_team_rsvp_summary(team)
        opponent = game.team2 if team == game.team1 else game.team1
        has_saved_default = bool(team.default_lineup and team.default_lineup.get('entries'))

        shorthanded_info = game.sync_shorthanded_automatic_outs()
        return {
            'game': game,
            'team': team,
            'shorthanded_info': shorthanded_info,
            'opponent': opponent,
            'entries': entries,
            'available_positions': available_positions,
            'periods': periods,
            'rsvp_summary': rsvp_summary,
            'sport': sport,
            'coed_status': coed_status,
            'has_saved_default': has_saved_default,
            'is_playoff': is_playoff,
            'allow_emergency_subs': bool(league_obj and league_obj.allow_emergency_subs),
            'available_subs': (CustomUser.objects.filter(
                Q(church=team.church) | Q(is_sub_available=True) | Q(is_free_agent=True)
            ).exclude(id__in=[entry.player_id for entry in entries]).distinct()[:15]) if (league_obj and league_obj.allow_emergency_subs and not is_playoff) else [],
        }


class GameLineupPrintView(View):
    """Clean, print-optimized umpire and dugout lineup card (single team or side-by-side/stacked matchup)."""

    def _build_print_panel(self, game: Game, team: Team, sport: str) -> dict[str, Any]:
        entries = list(
            game.lineup_entries.filter(team=team)
            .select_related('player')
            .order_by('batting_order', 'id')
        )
        seen = set()
        deduped = []
        for e in entries:
            if e.player_id is None or e.player_id not in seen:
                if e.player_id is not None:
                    seen.add(e.player_id)
                deduped.append(e)
        active_lineup = [e for e in deduped if e.is_present]
        bench_substitutes = [e for e in deduped if not e.is_present]
        return {
            'team': team,
            'opponent': game.team2 if team == game.team1 else game.team1,
            'active_lineup': active_lineup,
            'bench_substitutes': bench_substitutes,
            'sport': sport,
        }

    def get(self, request, game_id: int, team_id: int):
        game = get_object_or_404(
            Game.objects.select_related('season__league', 'team1__church', 'team2__church'),
            id=game_id
        )
        team = get_object_or_404(Team.objects.select_related('church', 'captain', 'season__league'), id=team_id)
        if team not in (game.team1, game.team2):
            messages.error(request, f"{team.name} is not in this game.")
            return redirect('game_detail', game_id=game.id)

        game.ensure_lineups_initialized()
        sport = game.season.league.sport if (game.season and game.season.league) else 'softball'
        show_both = request.GET.get('both') in ('1', 'true', 'yes')
        if show_both:
            panels = [
                self._build_print_panel(game, game.team1, sport),
                self._build_print_panel(game, game.team2, sport),
            ]
        else:
            panels = [self._build_print_panel(game, team, sport)]

        primary = panels[0] if len(panels) == 1 else self._build_print_panel(game, team, sport)
        return render(request, 'leagues/lineup_print.html', {
            'game': game,
            'team': team,
            'opponent': primary['opponent'],
            'active_lineup': primary['active_lineup'],
            'bench_substitutes': primary['bench_substitutes'],
            'panels': panels,
            'show_both': show_both,
            'sport': sport,
        })


class UserCalendarIcsView(View):
    """Personalized iCalendar (.ics) feed of all scheduled games for the logged-in user."""

    def get(self, request):
        if not request.user.is_authenticated:
            return HttpResponseForbidden("Please log in to download your personalized schedule.")

        user_teams = Team.objects.filter(Q(players=request.user) | Q(captain=request.user)).distinct()
        games = Game.objects.filter(
            Q(team1__in=user_teams) | Q(team2__in=user_teams)
        ).select_related('team1', 'team2', 'season', 'season__league').distinct().order_by('date')

        cal_name = f"My SportsBall Games ({request.user.get_full_name() or request.user.username})"
        ics_body = generate_ics_feed(games, calendar_name=cal_name, request=request)
        filename = "my_church_sports_schedule.ics"

        response = HttpResponse(ics_body, content_type='text/calendar; charset=utf-8')
        response['Content-Disposition'] = f'attachment; filename="{filename}"'
        return response
