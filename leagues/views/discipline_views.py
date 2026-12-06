"""
Views for Disciplinary Hub, Player Reinstatements, Incident Reports,
Sportsmanship Evaluations, and League Renewal Dashboard.
"""

from __future__ import annotations
import datetime
import json
from typing import Any
from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.generic import View
from leagues.models import League, Season, Game, Team, PlayerDisciplinaryRecord, GameSportsmanshipRating
from leagues.views.mixins import LeagueAdminRequiredMixin
from leagues.services import discipline_service
from users.models import CustomUser


def _parse_suspended_until(raw: str | None):
    raw = (raw or '').strip()
    if not raw:
        return None
    for fmt in ('%Y-%m-%dT%H:%M', '%Y-%m-%d'):
        try:
            dt = datetime.datetime.strptime(raw, fmt)
            return timezone.make_aware(dt) if timezone.is_naive(dt) else dt
        except ValueError:
            pass
    return None


class ManageDisciplinaryHubView(LeagueAdminRequiredMixin, View):
    """Commissioner and Committee interface to review incidents, issue suspensions, or ban participants."""

    def _redirect_hub(self, request, league_id: int):
        season_id = request.POST.get('season_id') or request.GET.get('season')
        url = reverse('manage_disciplinary_hub', args=[league_id])
        if season_id and str(season_id).isdigit():
            return redirect(f"{url}?season={season_id}")
        return redirect(url)

    def get(self, request, league_id: int):
        league = self.get_league()
        season_param = request.GET.get('season')
        back_season = league.seasons.filter(id=season_param).first() if (season_param and season_param.isdigit()) else None

        records = list(
            PlayerDisciplinaryRecord.objects.filter(league=league)
            .select_related('player', 'team', 'issued_by')
            .order_by('-issued_at')
        )
        prior_counts = dict(
            PlayerDisciplinaryRecord.objects.values_list('player_id').annotate(total=Count('id'))
        )
        for r in records:
            r.global_record_count = prior_counts.get(r.player_id, 1)

        active_records = [r for r in records if r.is_currently_active()]
        past_records = [r for r in records if not r.is_currently_active()]

        league_teams = list(league.teams.select_related('season').prefetch_related('players').order_by('-season__start_date', 'name'))
        league_players = list(
            CustomUser.objects.filter(
                Q(teams__league=league) | Q(season_registrations__season__league=league)
            ).distinct().order_by('first_name', 'last_name')
        )

        player_primary_team = {}
        team_player_map = {}
        for t in league_teams:
            pids = [p.id for p in t.players.all()]
            team_player_map[str(t.id)] = pids
            for pid in pids:
                player_primary_team.setdefault(str(pid), t.id)

        player_prior_map = {str(p.id): prior_counts.get(p.id, 0) for p in league_players}

        return render(request, 'leagues/disciplinary_hub.html', {
            'league': league,
            'back_season': back_season,
            'records': records,
            'active_records': active_records,
            'past_records': past_records,
            'league_players': league_players,
            'league_teams': league_teams,
            'player_primary_team_json': json.dumps(player_primary_team),
            'team_players_json': json.dumps(team_player_map),
            'player_prior_json': json.dumps(player_prior_map),
        })

    def post(self, request, league_id: int):
        league = self.get_league()
        action = request.POST.get('action')

        if action == 'create_disciplinary_record':
            player_id = request.POST.get('player_id')
            team_id = request.POST.get('team_id') or None
            penalty_type = request.POST.get('penalty_type', 'game_count')
            reason = request.POST.get('reason', '').strip()
            games_count = int(request.POST.get('games_suspended_total', 1) or 1)
            suspended_until = _parse_suspended_until(request.POST.get('suspended_until'))
            dues_forfeited = bool(request.POST.get('dues_forfeited'))

            player = get_object_or_404(CustomUser, id=player_id)
            team = Team.objects.filter(id=team_id, league=league).first() if team_id else None

            rec = discipline_service.create_disciplinary_action(
                league=league,
                player=player,
                issued_by=request.user,
                penalty_type=penalty_type,
                reason=reason,
                team=team,
                games_count=games_count,
                suspended_until=suspended_until,
                dues_forfeited=dues_forfeited,
            )

            if penalty_type == 'permanent_expulsion':
                messages.warning(request, f"⛔ Participant {player.display_name} has been permanently expelled. Account deactivated.")
            else:
                messages.success(request, f"Recorded disciplinary action for {player.display_name}: {rec.get_penalty_type_display()}.")

        elif action == 'edit_disciplinary_record':
            rec = get_object_or_404(PlayerDisciplinaryRecord, id=request.POST.get('record_id'), league=league)
            team_id = request.POST.get('team_id') or None
            rec.team = Team.objects.filter(id=team_id, league=league).first() if team_id else None
            rec.penalty_type = request.POST.get('penalty_type', rec.penalty_type)
            rec.reason = (request.POST.get('reason') or rec.reason).strip()
            if rec.penalty_type == 'game_count':
                rec.games_suspended_total = max(1, int(request.POST.get('games_suspended_total', 1) or 1))
            elif rec.penalty_type == 'date_bound':
                parsed_dt = _parse_suspended_until(request.POST.get('suspended_until'))
                if parsed_dt:
                    rec.suspended_until = parsed_dt
            rec.save()
            messages.success(request, f"Updated ruling for {rec.player.display_name}.")

        elif action == 'reactivate_disciplinary_record':
            rec = get_object_or_404(PlayerDisciplinaryRecord.objects.select_related('player'), id=request.POST.get('record_id'), league=league)
            rec.status = 'active'
            rec.reinstated_at = None
            rec.save(update_fields=['status', 'reinstated_at'])
            if rec.penalty_type == 'permanent_expulsion':
                rec.player.is_expelled = True
                rec.player.is_active = False
                rec.player.save(update_fields=['is_expelled', 'is_active'])
            messages.success(request, f"Reactivated disciplinary ruling for {rec.player.display_name}.")

        elif action == 'delete_disciplinary_record':
            rec = get_object_or_404(PlayerDisciplinaryRecord.objects.select_related('player'), id=request.POST.get('record_id'), league=league)
            player = rec.player
            was_expulsion = rec.penalty_type == 'permanent_expulsion' and rec.status == 'active'
            rec.delete()
            if was_expulsion and not PlayerDisciplinaryRecord.objects.filter(
                player=player, penalty_type='permanent_expulsion', status='active'
            ).exists():
                player.is_expelled = False
                player.is_active = True
                player.save(update_fields=['is_expelled', 'is_active'])
            messages.info(request, f"Deleted disciplinary record for {player.display_name}.")

        return self._redirect_hub(request, league.id)


class ReinstateDisciplinaryPenaltyView(LeagueAdminRequiredMixin, View):
    """Allows commissioner to rescind/lift an active suspension early."""

    def post(self, request, record_id: int):
        record = get_object_or_404(
            PlayerDisciplinaryRecord.objects.select_related('league', 'player'),
            id=record_id
        )
        self.league = record.league
        if not self.test_func():
            return self.handle_no_permission()

        notes = request.POST.get('reinstatement_notes', '').strip()
        discipline_service.reinstate_player_penalty(record, notes, request.user)
        messages.success(request, f"✓ Lifted suspension for {record.player.display_name}. Player is reinstated.")
        next_url = request.POST.get('next', '')
        if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}):
            return redirect(next_url)
        return redirect('manage_disciplinary_hub', league_id=record.league.id)


class ReportGameIncidentView(LoginRequiredMixin, View):
    """Allows assigned official, umpire, or coach to report game conduct or ejections."""

    def post(self, request, game_id: int):
        game = get_object_or_404(Game.objects.select_related('season__league', 'team1', 'team2'), id=game_id)
        if not request.user.can_score_game(game):
            messages.error(request, "Permission denied to report incident for this game.")
            return redirect('game_detail', game_id=game.id)

        player_id = request.POST.get('player_id')
        player = get_object_or_404(CustomUser, id=player_id)
        incident_type = request.POST.get('incident_type', 'misconduct')
        description = request.POST.get('description', '').strip()
        is_ejection = bool(request.POST.get('is_ejection'))

        rec, msg = discipline_service.record_incident_report(
            game=game,
            player=player,
            reporting_user=request.user,
            incident_type=incident_type,
            description=description,
            is_ejection=is_ejection
        )

        if is_ejection:
            messages.warning(request, msg)
        else:
            messages.info(request, msg)

        return redirect('game_detail', game_id=game.id)


class SubmitSportsmanshipRatingView(LoginRequiredMixin, View):
    """Submits 1-5 star fellowship, referee respect, and bench decorum scores for a team."""

    def post(self, request, game_id: int):
        game = get_object_or_404(Game.objects.select_related('season__league', 'team1', 'team2'), id=game_id)
        rated_team_id = request.POST.get('rated_team_id')
        rated_team = get_object_or_404(Team, id=rated_team_id)

        if rated_team.id not in (game.team1_id, game.team2_id):
            messages.error(request, "Invalid team selected for this matchup.")
            return redirect('game_detail', game_id=game.id)

        is_assigned_official = game.official_assignments.filter(official=request.user).exists()
        is_commish = request.user.is_overall_commissioner or (game.season and request.user.can_manage_league(game.season.league))
        is_team1_coach = (game.team1.captain_id == request.user.id)
        is_team2_coach = (game.team2.captain_id == request.user.id)
        is_coach = is_team1_coach or is_team2_coach

        if not (is_assigned_official or is_commish or is_coach):
            messages.error(request, "Only participating team coaches and assigned game officials can evaluate sportsmanship.")
            return redirect('game_detail', game_id=game.id)

        if is_coach and not (is_assigned_official or is_commish):
            if (is_team1_coach and not is_team2_coach and rated_team.id == game.team1_id) or (
                is_team2_coach and not is_team1_coach and rated_team.id == game.team2_id
            ):
                messages.error(request, "Coaches can only submit sportsmanship evaluations for the opposing team.")
                return redirect('game_detail', game_id=game.id)

        try:
            score = int(request.POST.get('score', 5))
            respect = int(request.POST.get('respect_for_officials', 5))
            bench = int(request.POST.get('bench_conduct', 5))
        except (ValueError, TypeError):
            score, respect, bench = 5, 5, 5

        notes = request.POST.get('notes', '').strip()

        discipline_service.record_sportsmanship_rating(
            game=game,
            rated_team=rated_team,
            evaluator=request.user,
            score=score,
            respect_for_officials=respect,
            bench_conduct=bench,
            notes=notes
        )

        messages.success(request, f"✓ Thank you! Sportsmanship rating ({score}★) recorded for {rated_team.name}.")
        return redirect('game_detail', game_id=game.id)


class ManageSportsmanshipDashboardView(LeagueAdminRequiredMixin, View):
    """League Committee dashboard reviewing team fellowship scores and customizable renewal thresholds."""

    def _redirect_dash(self, request, league_id: int):
        season_id = request.POST.get('season_id') or request.GET.get('season')
        url = reverse('manage_sportsmanship_dashboard', args=[league_id])
        if season_id and str(season_id).isdigit():
            return redirect(f"{url}?season={season_id}")
        return redirect(url)

    def get(self, request, league_id: int):
        league = self.get_league()
        season_param = request.GET.get('season')
        back_season = league.seasons.filter(id=season_param).first() if (season_param and season_param.isdigit()) else None

        teams_summary = discipline_service.get_league_sportsmanship_rankings(league)
        ratings = list(
            GameSportsmanshipRating.objects
            .filter(rated_team__league=league)
            .select_related('game', 'game__team1', 'game__team2', 'evaluator', 'rated_team')
            .order_by('-created_at')
        )

        # Detect Coach vs. Official discrepancies (>= 2.0 stars apart on the same game & team)
        pair_scores = {}
        for rt in ratings:
            if not rt.game_id:
                continue
            pair = (rt.game_id, rt.rated_team_id)
            bucket = pair_scores.setdefault(pair, {'coach': [], 'official': []})
            if rt.evaluator_role in ('coach', 'official'):
                bucket[rt.evaluator_role].append(rt.score)

        split_pairs = set()
        split_counts_by_team = {}
        for pair, bucket in pair_scores.items():
            if bucket['coach'] and bucket['official']:
                coach_avg = sum(bucket['coach']) / len(bucket['coach'])
                official_avg = sum(bucket['official']) / len(bucket['official'])
                if abs(coach_avg - official_avg) >= 2.0:
                    split_pairs.add(pair)
                    split_counts_by_team[pair[1]] = split_counts_by_team.get(pair[1], 0) + 1

        for item in teams_summary:
            item['split_review_count'] = split_counts_by_team.get(item['team'].id, 0)

        team_reviews_map = {}
        for rt in ratings:
            tid = str(rt.rated_team_id)
            team_reviews_map.setdefault(tid, []).append({
                'date': timezone.localtime(rt.created_at).strftime('%b %d, %Y') if rt.created_at else '',
                'matchup': f"{rt.game.team1.name} vs {rt.game.team2.name}" if rt.game_id else 'General Review',
                'evaluator': rt.evaluator.display_name if rt.evaluator_id else 'Reviewer',
                'role': rt.get_evaluator_role_display(),
                'score': rt.score,
                'respect': rt.respect_for_officials,
                'bench': rt.bench_conduct,
                'notes': rt.notes,
                'split_flag': bool(rt.game_id and (rt.game_id, rt.rated_team_id) in split_pairs),
            })

        return render(request, 'leagues/sportsmanship_dashboard.html', {
            'league': league,
            'back_season': back_season,
            'teams_summary': teams_summary,
            'team_reviews_json': json.dumps(team_reviews_map),
            'standing_choices': Team.SPORTSMANSHIP_STANDING_CHOICES,
        })

    def post(self, request, league_id: int):
        league = self.get_league()
        if 'update_thresholds' in request.POST or request.POST.get('action') == 'update_thresholds':
            try:
                good_val = float(request.POST.get('sportsmanship_good_threshold', 4.0))
                rev_val = float(request.POST.get('sportsmanship_review_threshold', 3.0))
                league.sportsmanship_good_threshold = good_val
                league.sportsmanship_review_threshold = rev_val
                league.save(update_fields=['sportsmanship_good_threshold', 'sportsmanship_review_threshold'])
                messages.success(request, f"✓ Updated league sportsmanship thresholds: Good Standing >= {good_val:.2f}, Review >= {rev_val:.2f}.")
            except (ValueError, TypeError):
                messages.error(request, "Invalid threshold values entered.")

        elif request.POST.get('action') == 'update_team_standing':
            team = get_object_or_404(Team, id=request.POST.get('team_id'), league=league)
            standing = request.POST.get('sportsmanship_standing', 'auto')
            valid = {c[0] for c in Team.SPORTSMANSHIP_STANDING_CHOICES}
            if standing in valid:
                team.sportsmanship_standing = standing
                team.sportsmanship_review_notes = (request.POST.get('sportsmanship_review_notes') or '').strip()
                team.save(update_fields=['sportsmanship_standing', 'sportsmanship_review_notes'])
                messages.success(request, f"Updated renewal standing for {team.name}: {team.get_sportsmanship_standing_display()}.")

        return self._redirect_dash(request, league.id)
