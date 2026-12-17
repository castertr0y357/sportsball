"""
Views for Live Dugout Console, Action processing API, Batch offline sync,
Live game state polling, Public GameCast, and Practice Sandbox.
"""

from __future__ import annotations
import json
from typing import Any
from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.generic import View, TemplateView
from leagues.models import Game, League
from leagues.views.mixins import ScorekeeperAccessMixin, JsonResponseMixin
from leagues.services import scoring_engine
from leagues.services.voice_announcer_service import VoiceAnnouncerService


class DugoutConsoleView(ScorekeeperAccessMixin, View):
    """Single-Operator Live Dugout Console with 1-tap scoreboard, lineup check-in & auto walk-up music."""

    def get(self, request, game_id: int):
        game = self.get_game()
        game.ensure_lineups_initialized()
        if not game.current_batter:
            game.advance_to_next_batter()
            game.save(update_fields=['current_batter', 'team1_batter_index', 'team2_batter_index'])

        is_locked = game.is_scorer_locked(request.user)
        if not is_locked:
            game.acquire_scorer_lock(request.user)
            game.save(update_fields=['active_scorer', 'active_scorer_expires_at'])

        state = scoring_engine.serialize_game_state(game)
        state['is_locked'] = is_locked
        game_sport = game.season.league.sport if (game.season and game.season.league) else None
        soundboard_effects = VoiceAnnouncerService.get_soundboard_catalog(sport=game_sport)
        active_voice_pack = game.get_effective_voice_pack()
        return render(request, 'leagues/dugout_console.html', {
            'game': game,
            'initial_state_json': json.dumps(state),
            'is_locked': is_locked,
            'active_scorer': game.active_scorer,
            'soundboard_effects': soundboard_effects,
            'soundboard_effects_json': json.dumps(soundboard_effects),
            'voice_pack': active_voice_pack,
        })


class RefTimerView(ScorekeeperAccessMixin, View):
    """Mobile-first Field Official timer & play-loop console synced with Live Console and GameCast."""

    def get(self, request, game_id: int):
        game = self.get_game()
        state = scoring_engine.serialize_game_state(game)
        return render(request, 'leagues/ref_timer.html', {
            'game': game,
            'initial_state_json': json.dumps(state),
        })


class DugoutActionView(LoginRequiredMixin, JsonResponseMixin, View):
    """AJAX endpoint for 1-tap Dugout Console actions with 10-state undo stack."""

    @transaction.atomic
    def post(self, request, game_id: int):
        game = get_object_or_404(
            Game.objects.select_related('season__league', 'team1__church', 'team2__church', 'current_batter', 'active_scorer'),
            id=game_id
        )
        if not request.user.can_score_game(game):
            return self.json_error('Permission denied: you cannot score this match', status=403)

        if game.status in ['completed', 'disputed'] or game.score_confirmed:
            return JsonResponse({
                'status': 'already_finalized',
                'error': 'This game was already marked final or disputed online. Stale offline actions were not applied.',
                'is_locked': True,
            }, status=409)

        try:
            payload = json.loads(request.body.decode('utf-8')) if request.body else request.POST
        except json.JSONDecodeError:
            payload = request.POST

        action = payload.get('action', '')

        if action == 'take_over_scoring':
            game.acquire_scorer_lock(request.user)
            game.log_score_event(request.user, 'scorer_takeover', f"Scorekeeping taken over by {request.user.display_name}")
            game.save(update_fields=['active_scorer', 'active_scorer_expires_at', 'score_audit_log'])
            state = scoring_engine.serialize_game_state(game)
            state['is_locked'] = False
            return JsonResponse(state)

        if game.is_scorer_locked(request.user):
            scorer_name = game.active_scorer.display_name if game.active_scorer else "another scorekeeper"
            return JsonResponse({
                'error': f"Game scoring is currently active by {scorer_name}. You are in view-only mode.",
                'locked': True,
                'active_scorer': scorer_name,
                'active_scorer_id': game.active_scorer_id,
            }, status=423)

        game.acquire_scorer_lock(request.user)

        if action == 'undo':
            success = game.pop_snapshot()
            if success:
                game.log_score_event(request.user, 'undo_play', f"Undone last action by {request.user.display_name}")
                game.save()
            state = scoring_engine.serialize_game_state(game)
            state['trigger_walkup'] = False
            state['is_locked'] = False
            state['undone'] = success
            return JsonResponse(state)

        # Mutating action
        if action == 'mark_final':
            game.push_snapshot()
            game.submit_score(request.user)
            game.log_play(f"FINAL SCORE: {game.team1.name} {game.team1_score}, {game.team2.name} {game.team2_score}")
            game.save()
            state = scoring_engine.serialize_game_state(game)
            state['trigger_walkup'] = False
            state['is_locked'] = False
            return JsonResponse(state)

        trigger_walkup, state = scoring_engine.apply_scoring_action(game, action, payload)
        state['trigger_walkup'] = trigger_walkup
        state['is_locked'] = False

        # Resolve announcer voice clips for play events and batter introductions
        announcement = VoiceAnnouncerService.resolve_play_announcement(game, action, payload)
        if announcement:
            state['announcement'] = announcement

        if trigger_walkup and game.current_batter:
            batter_intro = VoiceAnnouncerService.resolve_batter_intro(game, game.current_batter)
            state['batter_intro'] = batter_intro

        return JsonResponse(state)


class DugoutBatchSyncView(LoginRequiredMixin, JsonResponseMixin, View):
    """Flush and sync offline queued actions in chronological order."""

    @transaction.atomic
    def post(self, request, game_id: int):
        game = get_object_or_404(
            Game.objects.select_related('season__league', 'team1__church', 'team2__church', 'current_batter'),
            id=game_id
        )
        if not request.user.can_score_game(game):
            return self.json_error('Permission denied: you cannot score this match', status=403)

        if game.status in ['completed', 'disputed'] or game.score_confirmed:
            return JsonResponse({
                'status': 'already_finalized',
                'error': 'This game was already marked final or disputed online. Stale offline actions were not applied.',
                'is_locked': True,
            }, status=409)

        try:
            data = json.loads(request.body.decode('utf-8'))
            actions = data.get('actions', [])
        except Exception as e:
            return self.json_error(str(e), status=400)

        applied_count = 0
        for item in actions:
            act = item.get('action')
            if act:
                scoring_engine.apply_dugout_action_internal(game, act, item)
                applied_count += 1

        game.save()
        state = scoring_engine.serialize_game_state(game)
        state['synced_count'] = applied_count
        return JsonResponse(state)


class GameLiveStateView(View):
    """Public JSON endpoint polled by the Live GameCast view."""

    def get(self, request, game_id: int):
        game = get_object_or_404(
            Game.objects.select_related('season__league', 'team1', 'team2', 'current_batter'),
            id=game_id
        )
        return JsonResponse(scoring_engine.serialize_game_state(game))


class GamecastView(View):
    """Public mobile-friendly Live GameCast scoreboard & diamond view for parents and spectators."""

    def get(self, request, game_id: int):
        game = get_object_or_404(
            Game.objects.select_related('season__league', 'team1__church', 'team2__church', 'current_batter'),
            id=game_id
        )
        game.ensure_lineups_initialized()
        state = scoring_engine.serialize_game_state(game)
        return render(request, 'leagues/gamecast.html', {
            'game': game,
            'initial_state_json': json.dumps(state),
        })


class PracticeSandboxView(LoginRequiredMixin, View):
    """Interactive practice sandbox reusing the real Live Console with isolated per-user dummy games."""

    def get(self, request):
        sport = request.GET.get('sport', 'softball')
        reset = request.GET.get('reset') == '1'
        game = scoring_engine.get_or_create_practice_game(request.user, sport, reset=reset)
        state = scoring_engine.serialize_game_state(game)
        state['is_locked'] = False
        game_sport = game.season.league.sport if (game.season and game.season.league) else None
        soundboard_effects = VoiceAnnouncerService.get_soundboard_catalog(sport=game_sport)
        active_voice_pack = game.get_effective_voice_pack()
        return render(request, 'leagues/dugout_console.html', {
            'game': game,
            'initial_state_json': json.dumps(state),
            'is_locked': False,
            'active_scorer': game.active_scorer,
            'soundboard_effects': soundboard_effects,
            'soundboard_effects_json': json.dumps(soundboard_effects),
            'voice_pack': active_voice_pack,
            'is_practice_mode': True,
            'selected_sport': game.season.league.sport,
            'sports': [(k, v) for k, v in League.SPORT_CHOICES if k != 'other'],
        })


class TakeOverDugoutScoringView(LoginRequiredMixin, View):
    """Allows an authorized coach, referee, or commissioner to take over scoring lock."""

    @transaction.atomic
    def post(self, request, game_id: int):
        return self._takeover(request, game_id)

    def get(self, request, game_id: int):
        return self._takeover(request, game_id)

    def _takeover(self, request, game_id: int):
        game = get_object_or_404(
            Game.objects.select_related('season__league', 'team1__church', 'team2__church', 'active_scorer'),
            id=game_id
        )
        if not request.user.can_score_game(game):
            messages.error(request, "Permission denied: you cannot score this match.")
            return redirect('gamecast', game_id=game.id)

        game.acquire_scorer_lock(request.user)
        game.log_score_event(request.user, 'scorer_takeover', f"Scorekeeping control taken over by {request.user.display_name}")
        game.save(update_fields=['active_scorer', 'active_scorer_expires_at', 'score_audit_log'])

        if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.content_type == 'application/json':
            return JsonResponse({'status': 'ok', 'active_scorer': request.user.display_name, 'is_locked': False})

        messages.success(request, "Scorekeeping lock acquired. You are now the active scorer for this game.")
        return redirect('dugout_console', game_id=game.id)
