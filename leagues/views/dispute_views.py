"""
Views for Score Confirmations, Disputes, Commissioner Rulings, Bulk Finalizations, and Forfeits.
"""

from __future__ import annotations
from datetime import timedelta
from typing import Any
from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.shortcuts import get_object_or_404, redirect
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.generic import View
from leagues.models import Game, Team
from leagues.forms import ScoreDisputeForm, ScoreResolutionForm, ForfeitForm
from core.models import SystemSetting
from core.services.notifications import send_discord_notification


class ConfirmGameScoreView(LoginRequiredMixin, View):
    """1-Tap score confirmation by the opposing coach, referee, or commissioner."""

    def post(self, request, game_id: int):
        game = get_object_or_404(
            Game.objects.select_related('season__league', 'team1__church', 'team2__church', 'score_submitted_by'),
            id=game_id
        )
        if not request.user.can_score_game(game):
            messages.error(request, "Permission denied: you cannot verify scores for this match.")
            return redirect('game_detail', game_id=game.id)

        is_commish = request.user.is_overall_commissioner or (game.season and game.season.league and request.user.can_manage_league(game.season.league))
        assigned_official_ids = game.get_assigned_official_user_ids()
        is_assigned_official = request.user.id in assigned_official_ids

        # The user submitting the score cannot confirm their own score unless they are commissioner or assigned official
        if game.score_submitted_by == request.user and not (is_commish or is_assigned_official):
            messages.error(request, "Self-confirmation is not permitted. The opposing coach or an assigned official must verify the score.")
            return redirect('game_detail', game_id=game.id)

        if game.status not in ['pending_confirmation', 'disputed']:
            messages.info(request, f"Game score is already marked as {game.get_status_display()}.")
            return redirect('game_detail', game_id=game.id)

        game.confirm_score(request.user)
        messages.success(
            request,
            f"✓ Score confirmed! {game.team1.name} {game.team1_score} - {game.team2_score} {game.team2.name} is now official and recorded in standings."
        )
        return redirect('game_detail', game_id=game.id)


class DisputeGameScoreView(LoginRequiredMixin, View):
    """Participating coach, assigned official, or commissioner flags a match dispute for review."""

    def post(self, request, game_id: int):
        game = get_object_or_404(
            Game.objects.select_related('season__league', 'team1__church', 'team2__church', 'score_submitted_by'),
            id=game_id
        )
        is_commish = request.user.is_overall_commissioner or (
            game.season and game.season.league and request.user.can_manage_league(game.season.league)
        )
        assigned_official_ids = game.get_assigned_official_user_ids()
        is_assigned_official = request.user.id in assigned_official_ids
        is_coach = (game.team1.captain_id == request.user.id or game.team2.captain_id == request.user.id)

        if not (is_commish or is_assigned_official or is_coach or request.user.can_score_game(game)):
            messages.error(request, "Permission denied: you cannot file a dispute for this match.")
            return redirect('game_detail', game_id=game.id)

        if game.status not in ('completed', 'pending_confirmation'):
            messages.error(request, "Disputes can only be filed once a game score or forfeit has been recorded.")
            return redirect('game_detail', game_id=game.id)

        anchor = game.score_submitted_at or game.date
        window_hours = getattr(SystemSetting.get_settings(), 'dispute_window_hours', 48) or 48
        if not is_commish and anchor and (timezone.now() - anchor) > timedelta(hours=window_hours):
            messages.error(
                request,
                f"The {window_hours}-hour post-game dispute window has closed. Please contact your league commissioner to request an exception."
            )
            return redirect('game_detail', game_id=game.id)

        dispute_category = (request.POST.get('dispute_category') or 'score').strip()
        notes = request.POST.get('dispute_notes', '').strip()
        team1_score_str = request.POST.get('team1_score')
        team2_score_str = request.POST.get('team2_score')

        t1 = int(team1_score_str) if (team1_score_str and team1_score_str.isdigit()) else None
        t2 = int(team2_score_str) if (team2_score_str and team2_score_str.isdigit()) else None

        if not notes:
            notes = "Match outcome contested for commissioner review."

        game.dispute_score(
            request.user,
            notes=notes,
            opposing_t1_score=t1,
            opposing_t2_score=t2,
            category=dispute_category,
        )
        if game.season and game.season.league and game.season.league.discord_webhook_url:
            cat_label = game.get_dispute_category_display() or 'Dispute'
            send_discord_notification(
                game.season.league.discord_webhook_url,
                f"⚠️ Match {cat_label}: {game.team1.name} vs {game.team2.name} ({game.season.league.name}). Filed by {request.user.display_name}. Notes: {notes}"
            )
        messages.warning(
            request,
            "⚠️ Dispute logged for commissioner review. The league commissioner has been notified."
        )
        return redirect('game_detail', game_id=game.id)


class NoteGameProtestView(LoginRequiredMixin, View):
    """Logs an in-game 'Playing Under Protest' notation with a live game-state snapshot."""

    def post(self, request, game_id: int):
        game = get_object_or_404(
            Game.objects.select_related('season__league', 'team1', 'team2'),
            id=game_id
        )
        is_commish = request.user.is_overall_commissioner or (
            game.season and game.season.league and request.user.can_manage_league(game.season.league)
        )
        is_assigned_official = request.user.id in game.get_assigned_official_user_ids()
        is_coach = (game.team1.captain_id == request.user.id or game.team2.captain_id == request.user.id)

        if not (is_commish or is_assigned_official or is_coach or request.user.can_score_game(game)):
            messages.error(request, "Permission denied to note an in-game protest.")
            return redirect('game_detail', game_id=game.id)

        if game.status not in ('scheduled', 'in_progress'):
            messages.error(request, "Playing Under Protest can only be noted before or during an active game. Use Dispute Game after completion.")
            return redirect('game_detail', game_id=game.id)

        team_id = request.POST.get('protesting_team_id')
        protesting_team = get_object_or_404(Team, id=team_id)
        if protesting_team.id not in (game.team1_id, game.team2_id):
            messages.error(request, "Selected protesting team is not part of this matchup.")
            return redirect('game_detail', game_id=game.id)

        rule_or_call = (request.POST.get('rule_or_call') or '').strip()
        description = (request.POST.get('description') or '').strip()
        if not rule_or_call:
            messages.error(request, "Please enter the rule or call being protested.")
            return redirect('game_detail', game_id=game.id)

        game.note_under_protest(request.user, protesting_team, rule_or_call, description)
        if game.season and game.season.league and game.season.league.discord_webhook_url:
            send_discord_notification(
                game.season.league.discord_webhook_url,
                f"🚩 Playing Under Protest: {game.team1.name} vs {game.team2.name} ({protesting_team.name}). Call: {rule_or_call}"
            )
        messages.warning(
            request,
            f"🚩 Game noted as Playing Under Protest for {protesting_team.name}. Play continues and officials/commissioners can review after the game."
        )
        next_url = request.POST.get('next', '')
        if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}):
            return redirect(next_url)
        return redirect('game_detail', game_id=game.id)


class AddOfficialStatementView(LoginRequiredMixin, View):
    """Allows an assigned game official or commissioner to attach an official statement to a dispute/protest."""

    def post(self, request, game_id: int):
        game = get_object_or_404(Game.objects.select_related('season__league'), id=game_id)
        is_commish = request.user.is_overall_commissioner or (
            game.season and game.season.league and request.user.can_manage_league(game.season.league)
        )
        is_assigned_official = request.user.id in game.get_assigned_official_user_ids()
        if not (is_commish or is_assigned_official):
            messages.error(request, "Only assigned game officials or league commissioners can submit an official statement.")
            return redirect('game_detail', game_id=game.id)

        statement = (request.POST.get('official_statement') or '').strip()
        if not statement:
            messages.error(request, "Official statement cannot be empty.")
            return redirect('game_detail', game_id=game.id)

        entry = f"[{request.user.display_name}]: {statement}"
        existing = (game.official_dispute_statement or '').strip()
        game.official_dispute_statement = f"{existing}\n{entry}".strip() if existing else entry
        game.log_score_event(request.user, 'official_statement', f"Official statement added by {request.user.display_name}: {statement}")
        game.save(update_fields=['official_dispute_statement', 'score_audit_log'])
        messages.success(request, "✓ Official statement added to the game review record.")
        return redirect('game_detail', game_id=game.id)


class ResolveScoreDisputeView(LoginRequiredMixin, View):
    """Commissioner-exclusive ruling resolving a disputed score or an in-game protest."""

    def post(self, request, game_id: int):
        game = get_object_or_404(Game.objects.select_related('season__league', 'team1__church', 'team2__church'), id=game_id)
        is_commish = request.user.is_overall_commissioner or (game.season and game.season.league and request.user.can_manage_league(game.season.league))
        if not is_commish:
            messages.error(request, "Permission denied: Only League Commissioners can resolve disputes or protests.")
            return redirect('game_detail', game_id=game.id)

        try:
            t1_score = int(request.POST.get('team1_score', game.team1_score))
            t2_score = int(request.POST.get('team2_score', game.team2_score))
        except (ValueError, TypeError):
            messages.error(request, "Invalid score values provided.")
            return redirect('game_detail', game_id=game.id)

        notes = request.POST.get('resolution_notes', '').strip()
        protest_outcome = (request.POST.get('protest_outcome') or '').strip()

        game.team1_score = t1_score
        game.team2_score = t2_score
        game.status = 'completed'
        game.score_confirmed = True
        game.score_confirmed_by = request.user
        if notes:
            existing = f"{game.score_dispute_notes}\n" if game.score_dispute_notes else ""
            game.score_dispute_notes = f"{existing}[RESOLVED by {request.user.display_name}]: {notes}".strip()

        update_fields = [
            'team1_score', 'team2_score', 'status',
            'score_confirmed', 'score_confirmed_by',
            'score_dispute_notes', 'score_audit_log',
        ]
        outcome_label = ""
        if game.played_under_protest:
            clean_outcome = protest_outcome if protest_outcome in ('upheld', 'dismissed') else 'reviewed'
            details = dict(game.protest_details or {})
            details['resolution_outcome'] = clean_outcome
            details['resolved_by'] = request.user.display_name
            details['resolved_at'] = timezone.now().isoformat()
            details['resolution_notes'] = notes
            game.protest_details = details
            game.protest_resolved = True
            update_fields.extend(['protest_details', 'protest_resolved'])
            outcome_label = f" (Protest {clean_outcome.title()})"

        game.log_score_event(
            request.user,
            'dispute_resolved',
            f"Commissioner ruling{outcome_label}: {t1_score}-{t2_score}. Notes: {notes or 'No notes'}"
        )
        game.save(update_fields=update_fields)

        messages.success(
            request,
            f"✓ Ruling finalized{outcome_label}! Official score set to {game.team1.name} {t1_score} - {t2_score} {game.team2.name}."
        )
        return redirect('game_detail', game_id=game.id)


class BulkConfirmPendingScoresView(LoginRequiredMixin, View):
    """Overall commissioner 1-tap approval of all pending scores."""

    def post(self, request):
        if not request.user.is_overall_commissioner:
            messages.error(request, "Only league commissioners can bulk confirm scores.")
            return redirect('home')

        pending_games = Game.objects.filter(status='pending_confirmation')
        count = 0
        for g in pending_games:
            g.confirm_score(request.user)
            count += 1

        messages.success(request, f"✓ Successfully confirmed {count} pending game score(s). All standings updated.")
        return redirect('home')


class RecordGameForfeitView(LoginRequiredMixin, View):
    """1-Tap Forfeit scoring assistant."""

    def post(self, request, game_id: int):
        game = get_object_or_404(Game.objects.select_related('season__league', 'team1', 'team2'), id=game_id)
        if not request.user.can_score_game(game):
            messages.error(request, "Permission denied: you cannot score this match.")
            return redirect('game_detail', game_id=game.id)

        forfeiting_team_id = request.POST.get('forfeiting_team_id')
        if str(forfeiting_team_id) == str(game.team1.id):
            forfeiting_team = game.team1
        elif str(forfeiting_team_id) == str(game.team2.id):
            forfeiting_team = game.team2
        else:
            messages.error(request, "Invalid forfeiting team specified.")
            return redirect('game_detail', game_id=game.id)

        game.record_forfeit(forfeiting_team, request.user)
        messages.success(
            request,
            f"✓ Forfeit recorded. {forfeiting_team.name} forfeited. Final score recorded: {game.team1.name} {game.team1_score} - {game.team2_score} {game.team2.name}."
        )
        return redirect('game_detail', game_id=game.id)
