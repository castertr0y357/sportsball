"""
Domain scoring engine for diamond and court sports.
Encapsulates pitch-count tracking, runner advancement, run limit enforcement,
side retirement, volleyball sets, basketball fouls/timeouts, and undo snapshots.
"""

from __future__ import annotations
from datetime import date, timedelta
from typing import Any, Optional
from django.contrib.auth import get_user_model
from django.utils import timezone
from leagues.models import Game, GameLineupEntry, League, Season, Team
from stats.models import PlayerGameStat
from core.services.notifications import send_discord_notification


COUNT_TERMINATING_ACTIONS = (
    'single', 'double', 'triple', 'homerun', 'walk', 'out',
    'strikeout', 'sacrifice_fly', 'rbi_groundout', 'fielders_choice',
    'reached_on_error'
)


def _ser_player(player) -> Optional[dict[str, Any]]:
    """Lightweight player identity dict for diamond runner & last-out badges."""
    if not player:
        return None
    return {
        'id': player.id,
        'name': player.display_name,
        'jersey': player.jersey_number,
    }


def _flag_field_length(game: Game) -> int:
    """Return configured Flag Football field length in yards (default 60)."""
    league = game.season.league if (game.season and game.season.league) else None
    val = getattr(league, 'flag_field_length', None) if league else None
    return int(val or 60)


def _flag_start_yardline(field_len: int) -> int:
    """Return standard drive starting yardline for a given field length."""
    return 5 if field_len <= 50 else 10


def _format_flag_yardline(yardline: int, field_len: int) -> str:
    """Format offensive ball spot relative to Own/Midfield/Opp territory."""
    mid = field_len // 2
    y = int(yardline or 0)
    if y <= 0:
        return "Goal Line"
    if y == mid:
        return f"Midfield ({mid})"
    if y < mid:
        return f"Own {y}"
    return f"Opp {max(1, field_len - y)}"


def _peek_upcoming_batters(game: Game):
    """Returns (on_deck_player, in_the_hole_player) for the current batting team."""
    team = game.batting_team
    active_entries = game.get_active_lineup(team)
    if not active_entries:
        return None, None
    idx = (game.team1_batter_index if team == game.team1 else game.team2_batter_index) % len(active_entries)
    on_deck_entry = active_entries[idx]
    on_deck = None if on_deck_entry.is_automatic_out else on_deck_entry.player
    in_the_hole = None
    if len(active_entries) > 1:
        hole_entry = active_entries[(idx + 1) % len(active_entries)]
        in_the_hole = None if hole_entry.is_automatic_out else hole_entry.player
    return on_deck, in_the_hole


def serialize_batter(player) -> Optional[dict[str, Any]]:
    """Serializes the current batter profile and walk-up music data with sub-second precision."""
    if not player:
        return None
    walkup = player.get_active_walkup()
    return {
        'id': player.id,
        'name': player.display_name,
        'jersey_number': player.jersey_number,
        'walkup_song_title': walkup.get('title', ''),
        'walkup_song_url': walkup.get('url', ''),
        'walkup_start_seconds': walkup.get('start', 0.0),
        'walkup_duration_seconds': walkup.get('duration', 12.0),
        'is_vetoed': walkup.get('is_vetoed', False),
        'veto_reason': walkup.get('veto_reason', ''),
    }


def serialize_game_state(game: Game) -> dict[str, Any]:
    """Generates a complete snapshot of live game state for the client."""
    batting_team = game.batting_team
    on_deck, in_the_hole = _peek_upcoming_batters(game)
    team1_lineup = [
        {
            'entry_id': e.id,
            'order': e.batting_order,
            'player_id': e.player.id if e.player else None,
            'name': e.player.display_name if e.player else (e.vacant_label or 'AUTOMATIC OUT'),
            'jersey': e.player.jersey_number if e.player else '-',
            'is_present': e.is_present,
            'is_automatic_out': e.is_automatic_out,
            'position': e.get_position_for_inning(game.current_inning) or e.field_position,
            'base_position': e.field_position,
            'has_walkup': bool(e.player and (e.player.walkup_song_file or e.player.walkup_song_title)),
            'walkup_title': e.player.walkup_song_title if e.player else '',
            'courtesy_runner_id': e.courtesy_runner_id,
            'courtesy_runner_name': e.courtesy_runner.display_name if e.courtesy_runner else '',
            'courtesy_runner_jersey': e.courtesy_runner.jersey_number if e.courtesy_runner else None,
        }
        for e in game.lineup_entries.filter(team=game.team1).select_related('player', 'courtesy_runner').order_by('batting_order', 'id')
    ]
    team2_lineup = [
        {
            'entry_id': e.id,
            'order': e.batting_order,
            'player_id': e.player.id if e.player else None,
            'name': e.player.display_name if e.player else (e.vacant_label or 'AUTOMATIC OUT'),
            'jersey': e.player.jersey_number if e.player else '-',
            'is_present': e.is_present,
            'is_automatic_out': e.is_automatic_out,
            'position': e.get_position_for_inning(game.current_inning) or e.field_position,
            'base_position': e.field_position,
            'has_walkup': bool(e.player and (e.player.walkup_song_file or e.player.walkup_song_title)),
            'walkup_title': e.player.walkup_song_title if e.player else '',
            'courtesy_runner_id': e.courtesy_runner_id,
            'courtesy_runner_name': e.courtesy_runner.display_name if e.courtesy_runner else '',
            'courtesy_runner_jersey': e.courtesy_runner.jersey_number if e.courtesy_runner else None,
        }
        for e in game.lineup_entries.filter(team=game.team2).select_related('player', 'courtesy_runner').order_by('batting_order', 'id')
    ]
    last_out_player = game.last_out_team1 if batting_team == game.team1 else game.last_out_team2
    courtesy_prompt = None
    prompt_info = getattr(game, '_courtesy_prompt', None)
    if prompt_info and prompt_info.get('player'):
        entry = (
            game.lineup_entries
            .filter(team=batting_team, player=prompt_info['player'])
            .select_related('courtesy_runner', 'player')
            .first()
        )
        if entry and entry.courtesy_runner:
            courtesy_prompt = {
                'base': prompt_info['base'],
                'batter_id': entry.player_id,
                'batter_name': entry.player.display_name,
                'batter_jersey': entry.player.jersey_number,
                'runner_id': entry.courtesy_runner.id,
                'runner_name': entry.courtesy_runner.display_name,
                'runner_jersey': entry.courtesy_runner.jersey_number,
            }
    team1_intro = game.team1.get_active_intro() if game.team1 else {}
    team2_intro = game.team2.get_active_intro() if game.team2 else {}
    stat_cat_map = {
        'Hits': 'H',
        'Home Runs': 'HR',
        'Runs Scored': 'R',
        'Runs Batted In': 'RBI',
    }
    player_stats: dict[str, dict[str, int]] = {}
    for row in PlayerGameStat.objects.filter(game=game, category__in=stat_cat_map.keys()).values('player_id', 'category', 'value'):
        pid = str(row['player_id'])
        bucket = player_stats.setdefault(pid, {'H': 0, 'HR': 0, 'R': 0, 'RBI': 0})
        bucket[stat_cat_map[row['category']]] = row['value']

    live_clock_remaining = game.clock_seconds_remaining if game.clock_seconds_remaining is not None else 1200
    if game.clock_running and game.clock_last_started_at:
        elapsed_secs = int((timezone.now() - game.clock_last_started_at).total_seconds())
        if elapsed_secs > 0:
            live_clock_remaining = max(0, live_clock_remaining - elapsed_secs)

    return {
        'game_id': game.id,
        'player_stats': player_stats,
        'team1_intro': team1_intro,
        'team2_intro': team2_intro,
        'status': game.status,
        'status_display': game.get_status_display(),
        'team1_id': game.team1_id,
        'team2_id': game.team2_id,
        'team1_name': game.team1.name,
        'team2_name': game.team2.name,
        'team1_score': game.team1_score,
        'team2_score': game.team2_score,
        'team1_hits': game.team1_hits,
        'team2_hits': game.team2_hits,
        'active_scorer_id': game.active_scorer_id,
        'active_scorer_name': game.active_scorer.display_name if game.active_scorer else None,
        'active_scorer_expires_at': game.active_scorer_expires_at.isoformat() if game.active_scorer_expires_at else None,
        'score_confirmed': game.score_confirmed,
        'has_assigned_official': game.has_assigned_official,
        'current_inning': game.current_inning,
        'inning_half': game.inning_half,
        'inning_half_display': 'Top' if game.inning_half == 'top' else 'Bottom',
        'possession_side': 'home' if game.inning_half == 'bottom' else 'away',
        'batting_team_name': batting_team.name,
        'outs': game.outs,
        'runner_on_first': game.runner_on_first,
        'runner_on_second': game.runner_on_second,
        'runner_on_third': game.runner_on_third,
        'runners': {
            '1B': _ser_player(game.runner_first) if game.runner_on_first else None,
            '2B': _ser_player(game.runner_second) if game.runner_on_second else None,
            '3B': _ser_player(game.runner_third) if game.runner_on_third else None,
        },
        'last_out': _ser_player(last_out_player),
        'courtesy_runner_prompt': courtesy_prompt,
        'current_batter': serialize_batter(game.current_batter),
        'on_deck_batter': serialize_batter(on_deck),
        'in_the_hole_batter': serialize_batter(in_the_hole),
        'play_by_play': game.play_by_play or [],
        'team1_lineup': team1_lineup,
        'team2_lineup': team2_lineup,
        'is_diamond_sport': game.season.league.is_diamond_sport if game.season and game.season.league else False,
        'score_label': game.season.league.score_label if game.season and game.season.league else 'Points',
        'period_label': game.season.league.period_label if game.season and game.season.league else 'Period',
        'sport': game.season.league.sport if game.season and game.season.league else 'other',
        'enable_game_clock': game.season.league.enable_game_clock if game.season and game.season.league else False,
        'default_period_minutes': game.season.league.default_period_minutes if game.season and game.season.league else 20,
        'enable_flag_football_clocks': game.season.league.enable_flag_football_clocks if game.season and game.season.league else False,
        'enable_time_limit_clock': game.season.league.enable_time_limit_clock if game.season and game.season.league else False,
        'enable_timeout_clock': game.season.league.enable_timeout_clock if game.season and game.season.league else True,
        'clock_seconds_remaining': live_clock_remaining,
        'clock_running': game.clock_running,
        'clock_last_started_at': game.clock_last_started_at.isoformat() if game.clock_last_started_at else None,
        'balls': game.balls,
        'strikes': game.strikes,
        'courtesy_foul_used': game.courtesy_foul_used,
        'can_undo': bool(len(game.play_by_play_snapshots or []) > 0),
        'team1_fouls': game.team1_fouls,
        'team2_fouls': game.team2_fouls,
        'team1_bonus': bool(game.team2_fouls >= 7),
        'team1_double_bonus': bool(game.team2_fouls >= 10),
        'team2_bonus': bool(game.team1_fouls >= 7),
        'team2_double_bonus': bool(game.team1_fouls >= 10),
        'team1_timeouts_remaining': game.team1_timeouts_remaining,
        'team2_timeouts_remaining': game.team2_timeouts_remaining,
        'flag_field_length': _flag_field_length(game),
        'flag_down': game.flag_down or 1,
        'flag_yardline': game.flag_yardline if game.flag_yardline is not None else _flag_start_yardline(_flag_field_length(game)),
        'flag_yardline_label': _format_flag_yardline(
            game.flag_yardline if game.flag_yardline is not None else _flag_start_yardline(_flag_field_length(game)),
            _flag_field_length(game),
        ),
        'flag_pat_pending': bool(game.flag_pat_pending),
        'flag_pat_team': game.flag_pat_team or '',
        'flag_possession_team': 'team2' if game.inning_half == 'top' else 'team1',
        'current_set': game.current_set,
        'volleyball_sets': game.volleyball_sets or [],
        'volleyball_serving_team_id': game.volleyball_serving_team_id,
        'pickleball_server_number': game.pickleball_server_number or 2,
        'pickleball_is_singles': bool(game.pickleball_is_singles),
        'cornhole_bust_to_15': bool(game.cornhole_bust_to_15),
        'pickleball_score_call': (
            f"{game.team1_score if game.volleyball_serving_team_id == game.team1_id else game.team2_score}"
            f" \u2013 "
            f"{game.team2_score if game.volleyball_serving_team_id == game.team1_id else game.team1_score}"
            if game.pickleball_is_singles
            else f"{game.team1_score if game.volleyball_serving_team_id == game.team1_id else game.team2_score}"
                 f" \u2013 "
                 f"{game.team2_score if game.volleyball_serving_team_id == game.team1_id else game.team1_score}"
                 f" \u2013 "
                 f"{game.pickleball_server_number or 2}"
        ),
        'volleyball_set_cap': game.season.league.volleyball_set_cap if game.season and game.season.league else 27,
        'volleyball_tiebreak_cap': game.season.league.volleyball_tiebreak_cap if game.season and game.season.league else 17,
        'foul_out_limit': game.season.league.foul_out_limit if game.season and game.season.league else 5,
        'inning_run_limit': game.season.league.inning_run_limit if game.season and game.season.league else None,
        'allow_hr_over_inning_run_limit': game.season.league.allow_hr_over_inning_run_limit if game.season and game.season.league else False,
        'home_run_limit_per_game': game.season.league.home_run_limit_per_game if game.season and game.season.league else None,
        'team1_over_fence_hrs': game.team1_over_fence_hrs,
        'team2_over_fence_hrs': game.team2_over_fence_hrs,
        'current_half_runs': game.current_half_runs,
        'mercy_rule_alert': _serialize_mercy_alert(game.check_mercy_rule()),
        'walk_off_alert': check_walk_off(game),
        'enable_time_limit_alert': game.season.league.enable_time_limit_alert if game.season and game.season.league else False,
        'game_time_limit_minutes': game.season.league.game_time_limit_minutes if game.season and game.season.league else 55,
        'no_new_inning_minutes': game.season.league.no_new_inning_minutes if game.season and game.season.league else 50,
        'softball_count_1_1_start': game.season.league.softball_count_1_1_start if game.season and game.season.league else True,
        'allow_courtesy_foul': game.season.league.allow_courtesy_foul if game.season and game.season.league else True,
        'enable_international_tiebreaker': game.season.league.enable_international_tiebreaker if game.season and game.season.league else False,
        'is_forfeit': game.is_forfeit,
        'forfeit_winner_name': game.forfeit_winner.name if game.forfeit_winner else None,
    }


def increment_player_stat(player, game: Game, team: Team, category: str, delta: int = 1) -> None:
    """Safely increments a player's individual game statistic."""
    if not player or getattr(game, 'is_practice', False):
        return
    stat, created = PlayerGameStat.objects.get_or_create(
        player=player,
        game=game,
        category=category,
        defaults={'team': team, 'value': delta}
    )
    if not created:
        stat.value = max(0, stat.value + delta)
        stat.save(update_fields=['value'])
    if hasattr(game, '_stat_deltas'):
        game._stat_deltas.append({
            'player_id': player.id,
            'team_id': team.id,
            'category': category,
            'delta': delta,
        })


def _cap_runs_for_inning_limit(game: Game, runs_scored: int, *, over_fence_hr: bool = False) -> int:
    """Caps runs to remaining inning-run-limit room unless unlimited or over-the-fence HR exempted."""
    if not runs_scored:
        return 0
    league = game.season.league if (game.season and game.season.league) else None
    if not league or not league.inning_run_limit:
        return runs_scored
    if league.unlimited_runs_final_inning and game.current_inning >= 7:
        return runs_scored
    if over_fence_hr and league.allow_hr_over_inning_run_limit:
        return runs_scored
    remaining = max(0, league.inning_run_limit - game.current_half_runs)
    return min(runs_scored, remaining)


def _serialize_mercy_alert(mercy: dict[str, Any]) -> dict[str, Any]:
    """Converts Game.check_mercy_rule() output into a JSON-serializable payload."""
    if not mercy or not mercy.get('triggered'):
        return {'triggered': False}
    leader = mercy.get('leading_team')
    return {
        'triggered': True,
        'diff': mercy.get('diff'),
        'tier': mercy.get('tier'),
        'leading_team_id': leader.id if leader else None,
        'leading_team_name': leader.name if leader else None,
        'message': mercy.get('message', ''),
    }


def check_walk_off(game: Game) -> dict[str, Any]:
    """Detects a bottom-7+ walk-off lead or bottom-inning mercy-rule win by the Home team (team1)."""
    league = game.season.league if (game.season and game.season.league) else None
    is_diamond = league.is_diamond_sport if league else False
    if (
        is_diamond
        and game.status == 'in_progress'
        and game.inning_half == 'bottom'
        and game.team1_score > game.team2_score
    ):
        if game.current_inning >= 7:
            return {
                'triggered': True,
                'message': (
                    f"Walk-Off Win! {game.team1.name} takes a "
                    f"{game.team1_score}-{game.team2_score} lead in the Bottom of Inning {game.current_inning}."
                ),
            }
        mercy = game.check_mercy_rule()
        if mercy.get('triggered'):
            return {
                'triggered': True,
                'message': (
                    f"Walk-Off Mercy Rule Win! {game.team1.name} leads "
                    f"{game.team1_score}-{game.team2_score} in the Bottom of Inning {game.current_inning} "
                    f"({mercy.get('message', '')})."
                ),
            }
    return {'triggered': False, 'message': ''}


def check_inning_run_limit(game: Game, runs_added: int) -> bool:
    """Checks if batting team reached the inning run limit and auto-retires side if met."""
    if not runs_added:
        return False
    game.current_half_runs += runs_added
    league = game.season.league if (game.season and game.season.league) else None
    if not league or not league.inning_run_limit:
        return False
    if league.unlimited_runs_final_inning and game.current_inning >= 7:
        return False
    if game.current_half_runs >= league.inning_run_limit:
        handle_side_retired(game, reason=f"Inning run limit of {league.inning_run_limit} runs reached")
        return True
    return False


def _clear_bases(game: Game) -> None:
    game.runner_on_first = False
    game.runner_on_second = False
    game.runner_on_third = False
    game.runner_first = None
    game.runner_second = None
    game.runner_third = None


def _score_runner(runner, game: Game, batting_team: Team) -> None:
    if runner:
        increment_player_stat(runner, game, batting_team, 'Runs Scored', 1)


def _record_last_out(game: Game, team: Team, player) -> None:
    if not player:
        return
    if team == game.team1:
        game.last_out_team1 = player
    else:
        game.last_out_team2 = player


def handle_side_retired(game: Game, reason: str = "3 outs recorded") -> None:
    """Switches half inning, clears base runners, resets outs, and leaves batter blank until Next Batter."""
    game.outs = 0
    game.current_half_runs = 0
    _clear_bases(game)
    if game.inning_half == 'top':
        game.inning_half = 'bottom'
        game.log_play(f"Side retired ({reason})! Switching to Bottom of Inning {game.current_inning} ({game.team1.name} batting).")
    else:
        game.inning_half = 'top'
        game.current_inning += 1
        game.log_play(f"Side retired ({reason})! Switching to Top of Inning {game.current_inning} ({game.team2.name} batting).")
    game.current_batter = None
    game.reset_batter_count()


def apply_walk_outcome(game: Game, batter, batting_team: Team, batter_name: str) -> None:
    """Handles bases loaded walk or runner advances on base on balls."""
    runs_scored = 0
    r1 = game.runner_first if game.runner_on_first else None
    r2 = game.runner_second if game.runner_on_second else None
    r3 = game.runner_third if game.runner_on_third else None

    if game.runner_on_first and game.runner_on_second and game.runner_on_third:
        runs_scored = 1
        _score_runner(r3, game, batting_team)
        game.runner_third = r2
        game.runner_second = r1
    elif game.runner_on_first and game.runner_on_second:
        game.runner_on_third = True
        game.runner_third = r2
        game.runner_second = r1
    elif game.runner_on_first:
        game.runner_on_second = True
        game.runner_second = r1

    game.runner_on_first = True
    game.runner_first = batter

    if runs_scored:
        if batting_team == game.team1:
            game.team1_score += 1
        else:
            game.team2_score += 1
        increment_player_stat(batter, game, batting_team, 'Runs Batted In', 1)
        game.log_play(f"{batter_name} walks with bases loaded! (+1 run scores).")
    else:
        game.log_play(f"{batter_name} reaches first base (Walk / BB).")

    side_retired = check_inning_run_limit(game, runs_scored)
    if not side_retired:
        game.reset_batter_count()
        if batter:
            game._courtesy_prompt = {'base': '1B', 'player': batter}


def apply_dugout_action_internal(game: Game, action: str, payload: dict[str, Any]) -> bool:
    """
    Core state machine logic executing sport actions (diamond, court, clock, lineups).
    Returns True if walk-up music should be triggered.
    """
    trigger_walkup = False
    if game.status == 'scheduled' and action not in ('toggle_attendance', 'move_lineup', 'set_courtesy_runner'):
        game.status = 'in_progress'

    batting_team = game.batting_team
    batter = game.current_batter
    batter_name = batter.display_name if batter else batting_team.name

    if action == 'next_batter':
        new_batter = game.advance_to_next_batter()
        trigger_walkup = True
        if new_batter:
            game.log_play(f"Now batting for {batting_team.name}: #{new_batter.jersey_number or '-'} {new_batter.display_name}")

    elif action == 'single':
        if batting_team == game.team1:
            game.team1_hits += 1
        else:
            game.team2_hits += 1
        increment_player_stat(batter, game, batting_team, 'Hits', 1)

        runs_scored = 0
        r1 = game.runner_first if game.runner_on_first else None
        r2 = game.runner_second if game.runner_on_second else None
        r3 = game.runner_third if game.runner_on_third else None

        if game.runner_on_third:
            runs_scored += 1
            _score_runner(r3, game, batting_team)
            game.runner_on_third = False
            game.runner_third = None
        if game.runner_on_second:
            game.runner_on_third = True
            game.runner_third = r2
            game.runner_on_second = False
            game.runner_second = None
        if game.runner_on_first:
            game.runner_on_second = True
            game.runner_second = r1
        game.runner_on_first = True
        game.runner_first = batter

        runs_scored = _cap_runs_for_inning_limit(game, runs_scored)
        if runs_scored:
            if batting_team == game.team1:
                game.team1_score += runs_scored
            else:
                game.team2_score += runs_scored
            increment_player_stat(batter, game, batting_team, 'Runs Batted In', runs_scored)
            game.log_play(f"{batter_name} singles! ({runs_scored} run scores)")
        else:
            game.log_play(f"{batter_name} hits a single (runner on 1B).")

        side_retired = check_inning_run_limit(game, runs_scored)
        if not side_retired:
            game.reset_batter_count()
            if batter:
                game._courtesy_prompt = {'base': '1B', 'player': batter}

    elif action == 'double':
        if batting_team == game.team1:
            game.team1_hits += 1
        else:
            game.team2_hits += 1
        increment_player_stat(batter, game, batting_team, 'Hits', 1)

        runs_scored = 0
        r1 = game.runner_first if game.runner_on_first else None
        r2 = game.runner_second if game.runner_on_second else None
        r3 = game.runner_third if game.runner_on_third else None

        if game.runner_on_third:
            runs_scored += 1
            _score_runner(r3, game, batting_team)
            game.runner_on_third = False
            game.runner_third = None
        if game.runner_on_second:
            runs_scored += 1
            _score_runner(r2, game, batting_team)
            game.runner_on_second = False
            game.runner_second = None
        runner_on_first_to_third = False
        if game.runner_on_first:
            runner_on_first_to_third = True
            game.runner_on_first = False
            game.runner_first = None

        game.runner_on_second = True
        game.runner_second = batter
        if runner_on_first_to_third:
            game.runner_on_third = True
            game.runner_third = r1

        runs_scored = _cap_runs_for_inning_limit(game, runs_scored)
        if runs_scored:
            if batting_team == game.team1:
                game.team1_score += runs_scored
            else:
                game.team2_score += runs_scored
            increment_player_stat(batter, game, batting_team, 'Runs Batted In', runs_scored)
            game.log_play(f"{batter_name} doubles! ({runs_scored} run(s) scored)")
        else:
            game.log_play(f"{batter_name} hits a double (runner on 2B).")

        side_retired = check_inning_run_limit(game, runs_scored)
        if not side_retired:
            game.reset_batter_count()
            if batter:
                game._courtesy_prompt = {'base': '2B', 'player': batter}

    elif action == 'triple':
        if batting_team == game.team1:
            game.team1_hits += 1
        else:
            game.team2_hits += 1
        increment_player_stat(batter, game, batting_team, 'Hits', 1)

        runs_scored = int(game.runner_on_first) + int(game.runner_on_second) + int(game.runner_on_third)
        for occupied, runner in (
            (game.runner_on_first, game.runner_first),
            (game.runner_on_second, game.runner_second),
            (game.runner_on_third, game.runner_third),
        ):
            if occupied:
                _score_runner(runner, game, batting_team)
        _clear_bases(game)
        game.runner_on_third = True
        game.runner_third = batter

        runs_scored = _cap_runs_for_inning_limit(game, runs_scored)
        if runs_scored:
            if batting_team == game.team1:
                game.team1_score += runs_scored
            else:
                game.team2_score += runs_scored
            increment_player_stat(batter, game, batting_team, 'Runs Batted In', runs_scored)
            game.log_play(f"{batter_name} triples! ({runs_scored} run(s) scored)")
        else:
            game.log_play(f"{batter_name} hits a triple (runner on 3B).")

        side_retired = check_inning_run_limit(game, runs_scored)
        if not side_retired:
            game.reset_batter_count()
            if batter:
                game._courtesy_prompt = {'base': '3B', 'player': batter}

    elif action == 'walk':
        apply_walk_outcome(game, batter, batting_team, batter_name)

    elif action == 'homerun':
        inside_the_park = bool(payload.get('inside_the_park', False))
        league = game.season.league if (game.season and game.season.league) else None
        hr_limit = league.home_run_limit_per_game if league else None
        team_hrs = game.team1_over_fence_hrs if batting_team == game.team1 else game.team2_over_fence_hrs

        if not inside_the_park and hr_limit is not None and team_hrs >= hr_limit:
            _record_last_out(game, batting_team, batter)
            game.outs += 1
            game.log_play(
                f"HOME RUN LIMIT ({hr_limit}) exceeded by {batter_name} — Automatic Out ({game.outs} out)!"
            )
            if game.outs >= 3:
                handle_side_retired(game, reason="3 outs recorded")
            else:
                game.reset_batter_count()
        else:
            if not inside_the_park:
                if batting_team == game.team1:
                    game.team1_over_fence_hrs += 1
                else:
                    game.team2_over_fence_hrs += 1

            runners = int(game.runner_on_first) + int(game.runner_on_second) + int(game.runner_on_third)
            raw_runs = runners + 1
            runs_scored = _cap_runs_for_inning_limit(game, raw_runs, over_fence_hr=not inside_the_park)
            if batting_team == game.team1:
                game.team1_hits += 1
                game.team1_score += runs_scored
            else:
                game.team2_hits += 1
                game.team2_score += runs_scored

            for occupied, runner in (
                (game.runner_on_first, game.runner_first),
                (game.runner_on_second, game.runner_second),
                (game.runner_on_third, game.runner_third),
            ):
                if occupied:
                    _score_runner(runner, game, batting_team)
            _clear_bases(game)

            increment_player_stat(batter, game, batting_team, 'Hits', 1)
            increment_player_stat(batter, game, batting_team, 'Home Runs', 1)
            increment_player_stat(batter, game, batting_team, 'Runs Batted In', runs_scored)
            increment_player_stat(batter, game, batting_team, 'Runs Scored', 1)

            hr_label = "INSIDE-THE-PARK HOME RUN" if inside_the_park else "HOME RUN"
            game.log_play(f"{hr_label} by {batter_name}! ({runs_scored} R scored)")
            side_retired = check_inning_run_limit(game, runs_scored)
            if not side_retired:
                game.reset_batter_count()

    elif action == 'out':
        _record_last_out(game, batting_team, batter)
        game.outs += 1
        if game.outs >= 3:
            handle_side_retired(game, reason="3 outs recorded")
        else:
            game.log_play(f"{batter_name} recorded out ({game.outs} out).")
            game.reset_batter_count()

    elif action in ('sacrifice_fly', 'rbi_groundout'):
        _record_last_out(game, batting_team, batter)
        game.outs += 1
        runs_scored = 0
        if game.runner_on_third:
            runs_scored = 1
            _score_runner(game.runner_third, game, batting_team)
            game.runner_on_third = False
            game.runner_third = None
            if batting_team == game.team1:
                game.team1_score += 1
            else:
                game.team2_score += 1
            increment_player_stat(batter, game, batting_team, 'Runs Batted In', 1)

        act_label = "Sacrifice Fly" if action == 'sacrifice_fly' else "RBI Groundout"
        if runs_scored:
            game.log_play(f"{batter_name} hits {act_label}. Run scores! ({game.outs} out)")
        else:
            game.log_play(f"{batter_name} recorded out ({game.outs} out).")

        side_retired = check_inning_run_limit(game, runs_scored)
        if not side_retired:
            if game.outs >= 3:
                handle_side_retired(game, reason="3 outs recorded")
            else:
                game.reset_batter_count()

    elif action == 'fielders_choice':
        game.outs += 1
        out_player = None
        if game.runner_on_third:
            out_player = game.runner_third
            game.runner_on_third = False
            game.runner_third = None
        elif game.runner_on_second:
            out_player = game.runner_second
            game.runner_on_second = False
            game.runner_second = None
        elif game.runner_on_first:
            out_player = game.runner_first
            game.runner_on_first = False
            game.runner_first = None
        game.runner_on_first = True
        game.runner_first = batter
        _record_last_out(game, batting_team, out_player or batter)

        game.log_play(f"{batter_name} reaches on Fielder's Choice (out on basepaths, {game.outs} out).")
        if game.outs >= 3:
            handle_side_retired(game, reason="3 outs recorded")
        else:
            game.reset_batter_count()

    elif action == 'strikeout':
        _record_last_out(game, batting_team, batter)
        game.outs += 1
        style = payload.get('style', 'swinging')
        style_label = "swinging (K)" if style == 'swinging' else "looking (ꓘ)"
        game.log_play(f"{batter_name} strikes out {style_label} ({game.outs} out).")
        if game.outs >= 3:
            handle_side_retired(game, reason="3 outs recorded")
        else:
            game.reset_batter_count()

    elif action == 'reached_on_error':
        runs_scored = 0
        had_runners = bool(game.runner_on_first or game.runner_on_second or game.runner_on_third)
        r1 = game.runner_first if game.runner_on_first else None
        r2 = game.runner_second if game.runner_on_second else None
        r3 = game.runner_third if game.runner_on_third else None

        if game.runner_on_third:
            runs_scored += 1
            _score_runner(r3, game, batting_team)
            game.runner_on_third = False
            game.runner_third = None
        if game.runner_on_second:
            game.runner_on_third = True
            game.runner_third = r2
            game.runner_on_second = False
            game.runner_second = None
        if game.runner_on_first:
            game.runner_on_second = True
            game.runner_second = r1
        game.runner_on_first = False
        game.runner_first = None

        if not had_runners:
            game.runner_on_first = True
            game.runner_first = batter

        if runs_scored:
            if batting_team == game.team1:
                game.team1_score += runs_scored
            else:
                game.team2_score += runs_scored
            if had_runners:
                game.log_play(f"Error (E): runners advance 1 base ({runs_scored} run(s) scored)!")
            else:
                game.log_play(f"{batter_name} reaches on Error (E)! ({runs_scored} run(s) scored)")
        else:
            if had_runners:
                game.log_play("Error (E): runners advance 1 base.")
            else:
                game.log_play(f"{batter_name} reaches on Error (E).")

        side_retired = check_inning_run_limit(game, runs_scored)
        if not side_retired:
            game.reset_batter_count()
            if not had_runners and batter:
                game._courtesy_prompt = {'base': '1B', 'player': batter}

    elif action == 'advance_runner':
        from_base = payload.get('from_base')
        to_base = payload.get('to_base')
        moved_runner = None
        if from_base == '1B':
            moved_runner = game.runner_first
            game.runner_on_first = False
            game.runner_first = None
        elif from_base == '2B':
            moved_runner = game.runner_second
            game.runner_on_second = False
            game.runner_second = None
        elif from_base == '3B':
            moved_runner = game.runner_third
            game.runner_on_third = False
            game.runner_third = None

        runner_lbl = moved_runner.display_name if moved_runner else 'Runner'
        if to_base == 'home':
            scored = _cap_runs_for_inning_limit(game, 1)
            if scored:
                if batting_team == game.team1:
                    game.team1_score += scored
                else:
                    game.team2_score += scored
                _score_runner(moved_runner, game, batting_team)
            game.log_play(f"{runner_lbl} advances home and scores (+{scored} run for {batting_team.name})!")
            check_inning_run_limit(game, scored)
        elif to_base == 'out':
            _record_last_out(game, batting_team, moved_runner)
            game.outs += 1
            game.log_play(f"{runner_lbl} put out on basepath from {from_base} ({game.outs} out).")
            if game.outs >= 3:
                handle_side_retired(game, reason="3 outs recorded")
        elif to_base == '2B':
            cascaded_runs = 0
            if game.runner_on_second:
                r2 = game.runner_second
                if game.runner_on_third:
                    _score_runner(game.runner_third, game, batting_team)
                    cascaded_runs += 1
                game.runner_on_third = True
                game.runner_third = r2
            game.runner_on_second = True
            game.runner_second = moved_runner
            cascaded_runs = _cap_runs_for_inning_limit(game, cascaded_runs)
            if cascaded_runs:
                if batting_team == game.team1:
                    game.team1_score += cascaded_runs
                else:
                    game.team2_score += cascaded_runs
                game.log_play(f"{runner_lbl} advanced to 2B (cascaded +{cascaded_runs} run scored).")
                check_inning_run_limit(game, cascaded_runs)
            else:
                game.log_play(f"{runner_lbl} advanced to 2B.")
        elif to_base == '3B':
            cascaded_runs = 0
            if game.runner_on_third:
                _score_runner(game.runner_third, game, batting_team)
                cascaded_runs += 1
                game.runner_on_third = False
                game.runner_third = None
            if from_base == '1B' and game.runner_on_second:
                _score_runner(game.runner_second, game, batting_team)
                cascaded_runs += 1
                game.runner_on_second = False
                game.runner_second = None
            game.runner_on_third = True
            game.runner_third = moved_runner
            cascaded_runs = _cap_runs_for_inning_limit(game, cascaded_runs)
            if cascaded_runs:
                if batting_team == game.team1:
                    game.team1_score += cascaded_runs
                else:
                    game.team2_score += cascaded_runs
                game.log_play(f"{runner_lbl} advanced to 3B (lead runner(s) scored +{cascaded_runs} run).")
                check_inning_run_limit(game, cascaded_runs)
            else:
                game.log_play(f"{runner_lbl} advanced to 3B.")

    elif action == 'multi_out':
        raw_targets = payload.get('out_targets') or []
        valid_order = ('batter', '1B', '2B', '3B')
        targets = [t for t in valid_order if t in raw_targets]
        if targets:
            desc_map = {
                'batter': batter_name,
                '1B': game.runner_first.display_name if game.runner_first else 'Runner on 1B',
                '2B': game.runner_second.display_name if game.runner_second else 'Runner on 2B',
                '3B': game.runner_third.display_name if game.runner_third else 'Runner on 3B',
            }
            for t in targets:
                if t == 'batter':
                    _record_last_out(game, batting_team, batter)
                elif t == '1B' and game.runner_first:
                    _record_last_out(game, batting_team, game.runner_first)
                elif t == '2B' and game.runner_second:
                    _record_last_out(game, batting_team, game.runner_second)
                elif t == '3B' and game.runner_third:
                    _record_last_out(game, batting_team, game.runner_third)

            if '1B' in targets:
                game.runner_on_first = False
                game.runner_first = None
            if '2B' in targets:
                game.runner_on_second = False
                game.runner_second = None
            if '3B' in targets:
                game.runner_on_third = False
                game.runner_third = None
            if 'batter' not in targets and payload.get('batter_safe_at_first'):
                game.runner_on_first = True
                game.runner_first = batter

            game.outs += len(targets)
            out_desc = ', '.join(desc_map[t] for t in targets)
            if len(targets) >= 3:
                label = "TRIPLE PLAY (TP)"
            elif len(targets) == 2:
                label = "DOUBLE PLAY (DP)"
            else:
                label = "Multi-Out"
            game.log_play(f"Defensive {label} ({out_desc})! ({game.outs} out).")
            if game.outs >= 3:
                handle_side_retired(game, reason=f"{label} recorded")
            else:
                game.reset_batter_count()

    elif action in ('double_play', 'triple_play'):
        outs_added = 2 if action == 'double_play' else 3
        game.outs += outs_added
        label = "DOUBLE PLAY (DP)" if action == 'double_play' else "TRIPLE PLAY (TP)"
        game.log_play(f"Defensive {label}! ({game.outs} out).")
        if game.outs >= 3:
            handle_side_retired(game, reason=f"{label} recorded")
        else:
            game.reset_batter_count()

    elif action == 'count_ball':
        game.balls += 1
        if game.balls >= 4:
            apply_walk_outcome(game, batter, batting_team, batter_name)
        else:
            game.log_play(f"Ball {game.balls} to {batter_name} (Count: {game.balls}-{game.strikes}).")

    elif action == 'count_strike':
        game.strikes += 1
        if game.strikes >= 3:
            _record_last_out(game, batting_team, batter)
            game.outs += 1
            game.log_play(f"{batter_name} strikes out on Strike 3 ({game.outs} out).")
            if game.outs >= 3:
                handle_side_retired(game, reason="3 outs recorded")
            else:
                game.reset_batter_count()
        else:
            game.log_play(f"Strike {game.strikes} on {batter_name} (Count: {game.balls}-{game.strikes}).")

    elif action == 'count_foul':
        league = game.season.league if (game.season and game.season.league) else None
        allow_courtesy = league.allow_courtesy_foul if league else True
        if game.strikes < 2:
            game.strikes += 1
            game.log_play(f"Foul ball by {batter_name} (Count: {game.balls}-{game.strikes}).")
        elif game.strikes >= 2:
            if allow_courtesy and not game.courtesy_foul_used:
                game.courtesy_foul_used = True
                game.log_play(f"Foul ball by {batter_name} (Courtesy Foul used).")
            else:
                _record_last_out(game, batting_team, batter)
                game.outs += 1
                game.log_play(f"Foul ball with 2 strikes — Strike 3! {batter_name} out ({game.outs} out).")
                if game.outs >= 3:
                    handle_side_retired(game, reason="3 outs recorded")
                else:
                    game.reset_batter_count()

    elif action == 'reset_count':
        game.reset_batter_count()
        game.log_play(f"Count reset to {game.balls}-{game.strikes} for {batter_name}.")

    elif action == 'international_tiebreaker':
        last_out = game.last_out_team1 if batting_team == game.team1 else game.last_out_team2
        game.runner_on_second = True
        game.runner_second = last_out
        game.outs = 0
        who = f" ({last_out.display_name})" if last_out else ""
        game.log_play(f"International Tiebreaker: Runner placed on 2B{who} for {batting_team.name} with 0 outs.")

    elif action == 'run_plus':
        team_target = payload.get('team', 'batting')
        points = int(payload.get('points', 1))
        sport = game.season.league.sport if (game.season and game.season.league) else 'other'
        label = game.season.league.score_label if (game.season and game.season.league) else 'Pts'
        if team_target == 'team1' or (team_target == 'batting' and batting_team == game.team1):
            game.team1_score += points
            if sport == 'soccer':
                game.log_play(f"⚽ GOAL! {game.team1.name} scores! ({game.team2_score}-{game.team1_score})")
            else:
                game.log_play(f"+{points} {label} for {game.team1.name} ({game.team1_score}-{game.team2_score}).")
            if game.season and game.season.league and game.season.league.is_diamond_sport:
                check_inning_run_limit(game, points)
        else:
            game.team2_score += points
            if sport == 'soccer':
                game.log_play(f"⚽ GOAL! {game.team2.name} scores! ({game.team2_score}-{game.team1_score})")
            else:
                game.log_play(f"+{points} {label} for {game.team2.name} ({game.team1_score}-{game.team2_score}).")
            if game.season and game.season.league and game.season.league.is_diamond_sport:
                check_inning_run_limit(game, points)

    elif action == 'run_minus':
        team_target = payload.get('team', 'batting')
        points = int(payload.get('points', 1))
        if team_target == 'team1':
            game.team1_score = max(0, game.team1_score - points)
        else:
            game.team2_score = max(0, game.team2_score - points)

    elif action == 'toggle_base':
        base = payload.get('base')
        if base == '1B':
            game.runner_on_first = not game.runner_on_first
            if not game.runner_on_first:
                game.runner_first = None
        elif base == '2B':
            game.runner_on_second = not game.runner_on_second
            if not game.runner_on_second:
                game.runner_second = None
        elif base == '3B':
            game.runner_on_third = not game.runner_on_third
            if not game.runner_on_third:
                game.runner_third = None

    elif action == 'set_courtesy_runner':
        entry_id = payload.get('entry_id')
        runner_id = payload.get('runner_id')
        entry = GameLineupEntry.objects.filter(id=entry_id, game=game).first()
        if entry:
            runner_user = get_user_model().objects.filter(id=runner_id).first() if runner_id else None
            entry.courtesy_runner = runner_user
            entry.save(update_fields=['courtesy_runner'])

    elif action == 'swap_runner':
        base = payload.get('base')
        runner_id = payload.get('runner_id')
        runner_user = get_user_model().objects.filter(id=runner_id).first() if runner_id else None
        base_map = {
            '1B': ('runner_on_first', 'runner_first'),
            '2B': ('runner_on_second', 'runner_second'),
            '3B': ('runner_on_third', 'runner_third'),
        }
        if base in base_map and runner_user:
            attr_on, attr_fk = base_map[base]
            prev_runner = getattr(game, attr_fk)
            setattr(game, attr_on, True)
            setattr(game, attr_fk, runner_user)
            prev_label = prev_runner.display_name if prev_runner else 'runner'
            r_jersey = f"#{runner_user.jersey_number} " if runner_user.jersey_number is not None else ""
            game.log_play(f"[PR] {r_jersey}{runner_user.display_name} in to run for {prev_label} at {base}.")

    elif action == 'place_runner':
        base = payload.get('base')
        runner_id = payload.get('runner_id')
        runner_user = get_user_model().objects.filter(id=runner_id).first() if runner_id else None
        base_map = {
            '1B': ('runner_on_first', 'runner_first'),
            '2B': ('runner_on_second', 'runner_second'),
            '3B': ('runner_on_third', 'runner_third'),
        }
        if base in base_map:
            attr_on, attr_fk = base_map[base]
            setattr(game, attr_on, True)
            setattr(game, attr_fk, runner_user)
            if runner_user:
                r_jersey = f"#{runner_user.jersey_number} " if runner_user.jersey_number is not None else ""
                game.log_play(f"Placed {r_jersey}{runner_user.display_name} on {base}.")
            else:
                game.log_play(f"Placed runner on {base}.")

    elif action == 'flip_half':
        game.outs = 0
        game.current_half_runs = 0
        _clear_bases(game)
        if game.inning_half == 'top':
            game.inning_half = 'bottom'
        else:
            game.inning_half = 'top'
            game.current_inning += 1
        game.current_batter = None
        game.reset_batter_count()
        game.log_play(f"Half-inning advanced to {'Top' if game.inning_half == 'top' else 'Bottom'} {game.current_inning}.")

    elif action == 'advance_period':
        game.current_inning += 1
        sport = game.season.league.sport if (game.season and game.season.league) else 'other'
        period_lbl = game.season.league.period_label if (game.season and game.season.league) else 'Period'
        if sport == 'basketball' and game.current_inning == 3:
            game.team1_fouls = 0
            game.team2_fouls = 0
            game.log_play("Halftime complete — Quarter 3 underway (Team fouls reset).")
        elif sport == 'basketball' and game.current_inning > 4:
            game.log_play(f"Overtime {game.current_inning - 4} (OT {game.current_inning - 4}) underway.")
        elif sport == 'flag_football':
            if game.current_inning == 2:
                game.team1_timeouts_remaining = 3
                game.team2_timeouts_remaining = 3
                game.clock_seconds_remaining = 1800 if sport == 'soccer' else 1200
                game.clock_running = False
                game.clock_last_started_at = None
                game.log_play("Halftime complete — Half 2 underway (Timeouts & 20:00 clock reset).")
            elif game.current_inning > 2:
                game.log_play(f"Overtime {game.current_inning - 2} (OT {game.current_inning - 2}) underway.")
            else:
                game.log_play(f"Half {game.current_inning} underway.")
        elif sport == 'soccer':
            default_secs = ((game.season.league.default_period_minutes if (game.season and game.season.league) else None) or 30) * 60
            if game.current_inning == 2:
                game.clock_seconds_remaining = default_secs
                game.clock_running = False
                game.clock_last_started_at = None
                game.log_play(f"Halftime complete — Half 2 underway ({default_secs // 60}:00 clock reset).")
            elif game.current_inning > 2:
                game.log_play(f"Extra Time (ET {game.current_inning - 2}) underway.")
            else:
                game.log_play(f"Half {game.current_inning} underway.")
        else:
            game.log_play(f"{period_lbl} {game.current_inning} underway.")

    elif action == 'flag_set_yardline':
        field_len = _flag_field_length(game)
        old_yard = max(1, min(field_len - 1, int(game.flag_yardline or _flag_start_yardline(field_len))))
        if 'yardline' in payload:
            target = int(payload['yardline'])
        else:
            target = old_yard + int(payload.get('delta', 0))
        new_yard = max(1, min(field_len - 1, target))
        game.flag_yardline = new_yard
        markers = (field_len // 4, field_len // 2, (3 * field_len) // 4)
        crossed_first = new_yard > old_yard and any(old_yard < m <= new_yard for m in markers)
        yd_label = _format_flag_yardline(new_yard, field_len)
        if crossed_first:
            game.flag_down = 1
            game.log_play(f"1st Down! Ball spotted at {yd_label}.")
        else:
            game.log_play(f"Ball spotted at {yd_label} (Down {game.flag_down}).")

    elif action == 'flag_next_down':
        field_len = _flag_field_length(game)
        off_code = 'team2' if game.inning_half == 'top' else 'team1'
        off_name = game.team2.name if off_code == 'team2' else game.team1.name
        def_name = game.team1.name if off_code == 'team2' else game.team2.name
        if (game.flag_down or 1) >= 4:
            game.inning_half = 'bottom' if game.inning_half == 'top' else 'top'
            game.flag_down = 1
            game.flag_yardline = max(1, min(field_len - 1, field_len - (game.flag_yardline or _flag_start_yardline(field_len))))
            yd_label = _format_flag_yardline(game.flag_yardline, field_len)
            game.log_play(f"Turnover on Downs! {def_name} takes over at {yd_label}.")
        else:
            game.flag_down = (game.flag_down or 1) + 1
            down_str = {1: '1st', 2: '2nd', 3: '3rd', 4: '4th'}.get(game.flag_down, f"{game.flag_down}th")
            yd_label = _format_flag_yardline(game.flag_yardline, field_len)
            game.log_play(f"{down_str} Down for {off_name} at {yd_label}.")

    elif action == 'flag_first_down':
        field_len = _flag_field_length(game)
        game.flag_down = 1
        off_name = game.team2.name if game.inning_half == 'top' else game.team1.name
        yd_label = _format_flag_yardline(game.flag_yardline, field_len)
        game.log_play(f"1st Down for {off_name} at {yd_label}.")

    elif action == 'flag_touchdown':
        off_code = 'team2' if game.inning_half == 'top' else 'team1'
        if off_code == 'team1':
            game.team1_score += 6
            off_name = game.team1.name
        else:
            game.team2_score += 6
            off_name = game.team2.name
        game.flag_pat_pending = True
        game.flag_pat_team = off_code
        game.log_play(f"TOUCHDOWN {off_name}! (+6 pts — PAT attempt pending)")

    elif action == 'flag_pat':
        field_len = _flag_field_length(game)
        pat_code = game.flag_pat_team or ('team2' if game.inning_half == 'top' else 'team1')
        def_code = 'team1' if pat_code == 'team2' else 'team2'
        pat_name = game.team1.name if pat_code == 'team1' else game.team2.name
        def_name = game.team2.name if pat_code == 'team1' else game.team1.name
        res = payload.get('result', 'fail')
        if res == '1pt':
            if pat_code == 'team1':
                game.team1_score += 1
            else:
                game.team2_score += 1
            game.log_play(f"PAT GOOD (+1 pt) by {pat_name}!")
        elif res == '2pt':
            if pat_code == 'team1':
                game.team1_score += 2
            else:
                game.team2_score += 2
            game.log_play(f"2-PT CONVERSION GOOD (+2 pts) by {pat_name}!")
        elif res == 'def_return':
            if def_code == 'team1':
                game.team1_score += 2
            else:
                game.team2_score += 2
            game.log_play(f"DEFENSIVE PAT RETURN (+2 pts) by {def_name}!")
        else:
            game.log_play(f"PAT failed (no good) by {pat_name}.")
        game.flag_pat_pending = False
        game.flag_pat_team = ''
        game.inning_half = 'top' if def_code == 'team2' else 'bottom'
        game.flag_down = 1
        game.flag_yardline = _flag_start_yardline(field_len)

    elif action == 'flag_turnover':
        field_len = _flag_field_length(game)
        kind = payload.get('kind', 'manual')
        game.inning_half = 'bottom' if game.inning_half == 'top' else 'top'
        new_off_name = game.team1.name if game.inning_half == 'bottom' else game.team2.name
        game.flag_down = 1
        if kind == 'punt':
            game.flag_yardline = _flag_start_yardline(field_len)
        else:
            game.flag_yardline = max(1, min(field_len - 1, field_len - (game.flag_yardline or _flag_start_yardline(field_len))))
        yd_label = _format_flag_yardline(game.flag_yardline, field_len)
        msg_map = {
            'interception': f"INTERCEPTION! {new_off_name} takes over at {yd_label}.",
            'fumble': f"FUMBLE RECOVERY! {new_off_name} takes over at {yd_label}.",
            'punt': f"Punt — {new_off_name} takes over at {yd_label}.",
            'downs': f"Turnover on Downs! {new_off_name} takes over at {yd_label}.",
        }
        game.log_play(msg_map.get(kind, f"Possession switched to {new_off_name} at {yd_label}."))

    elif action == 'flag_pick_six':
        off_code = 'team2' if game.inning_half == 'top' else 'team1'
        def_code = 'team1' if off_code == 'team2' else 'team2'
        if def_code == 'team1':
            game.team1_score += 6
            def_name = game.team1.name
        else:
            game.team2_score += 6
            def_name = game.team2.name
        game.inning_half = 'top' if def_code == 'team2' else 'bottom'
        game.flag_pat_pending = True
        game.flag_pat_team = def_code
        game.log_play(f"PICK-SIX! Defensive Touchdown by {def_name}! (+6 pts — PAT pending)")

    elif action == 'flag_safety':
        field_len = _flag_field_length(game)
        off_code = 'team2' if game.inning_half == 'top' else 'team1'
        def_code = 'team1' if off_code == 'team2' else 'team2'
        if def_code == 'team1':
            game.team1_score += 2
            def_name = game.team1.name
        else:
            game.team2_score += 2
            def_name = game.team2.name
        game.inning_half = 'top' if def_code == 'team2' else 'bottom'
        game.flag_down = 1
        game.flag_yardline = _flag_start_yardline(field_len)
        game.log_play(f"SAFETY! +2 pts to {def_name} — {def_name} takes possession at Own {game.flag_yardline}.")

    elif action == 'flag_ref_event':
        field_len = _flag_field_length(game)
        off_name = game.team2.name if game.inning_half == 'top' else game.team1.name
        def_name = game.team1.name if game.inning_half == 'top' else game.team2.name
        ev = payload.get('event', '')
        yard_delta = int(payload.get('yard_delta', 0) or 0)
        if yard_delta != 0:
            cur_yd = int(game.flag_yardline or _flag_start_yardline(field_len))
            game.flag_yardline = max(1, min(field_len - 1, cur_yd + yard_delta))
        if ev == 'pass_interference':
            game.flag_down = 1
        elif payload.get('advance_down'):
            if (game.flag_down or 1) >= 4:
                game.inning_half = 'bottom' if game.inning_half == 'top' else 'top'
                game.flag_down = 1
                game.flag_yardline = max(1, min(field_len - 1, field_len - (game.flag_yardline or _flag_start_yardline(field_len))))
            else:
                game.flag_down = (game.flag_down or 1) + 1
        yd_label = _format_flag_yardline(game.flag_yardline, field_len)
        labels = {
            'pass_complete': f"Pass Complete — {off_name} ({yd_label}).",
            'run': f"Run Play — {off_name} ({yd_label}).",
            'incomplete': f"Incomplete Pass — {off_name} ({yd_label}).",
            'out_of_bounds': f"Out of Bounds — {off_name} ({yd_label}).",
            'delay_of_game': f"PENALTY: Delay of Game (-5 yds) on {off_name} -> {yd_label}.",
            'false_start': f"PENALTY: False Start (-5 yds) on {off_name} -> {yd_label}.",
            'flag_guarding': f"PENALTY: Flag Guarding (-10 yds) on {off_name} -> {yd_label}.",
            'pass_interference': f"PENALTY: Pass Interference on {def_name} — Automatic 1st Down for {off_name}.",
        }
        game.log_play(labels.get(ev, f"Official event ({ev}) — {off_name} at {yd_label}."))

    elif action == 'toggle_possession':
        game.inning_half = 'bottom' if game.inning_half == 'top' else 'top'
        poss_team = game.team1.name if game.inning_half == 'bottom' else game.team2.name
        game.log_play(f"Possession arrow: {poss_team}.")

    elif action == 'clock_update':
        if 'remaining' in payload:
            game.clock_seconds_remaining = int(payload['remaining'])
        if 'running' in payload:
            game.clock_running = bool(payload['running'])
            game.clock_last_started_at = timezone.now() if game.clock_running else None

    elif action == 'team_foul':
        target_team_code = payload.get('team', 'team1')
        if target_team_code == 'team1':
            game.team1_fouls += 1
            foul_count = game.team1_fouls
            t_name = game.team1.name
        else:
            game.team2_fouls += 1
            foul_count = game.team2_fouls
            t_name = game.team2.name

        bonus_str = ""
        if foul_count == 7:
            bonus_str = " (BONUS 1-and-1 Active!)"
        elif foul_count >= 10:
            bonus_str = " (DOUBLE BONUS 2-Shots Active!)"
        game.log_play(f"Team foul on {t_name} (Foul #{foul_count}){bonus_str}.")

    elif action == 'reset_fouls_half':
        game.team1_fouls = 0
        game.team2_fouls = 0
        game.log_play("Team fouls reset for new period/half.")

    elif action == 'use_timeout':
        target_team_code = payload.get('team', 'team1')
        if target_team_code == 'team1':
            game.team1_timeouts_remaining = max(0, game.team1_timeouts_remaining - 1)
            rem = game.team1_timeouts_remaining
            t_name = game.team1.name
        else:
            game.team2_timeouts_remaining = max(0, game.team2_timeouts_remaining - 1)
            rem = game.team2_timeouts_remaining
            t_name = game.team2.name
        game.log_play(f"Timeout called by {t_name} ({rem} remaining).")

    elif action == 'player_foul':
        player_id = payload.get('player_id')
        player = get_user_model().objects.filter(id=player_id).first()
        if player:
            increment_player_stat(player, game, batting_team, 'Fouls', 1)
            stat = PlayerGameStat.objects.filter(player=player, game=game, category='Fouls').first()
            foul_val = stat.value if stat else 1
            limit = game.season.league.foul_out_limit if (game.season and game.season.league) else 5
            jersey = f"#{player.jersey_number} " if player.jersey_number else ""
            if foul_val >= limit:
                game.log_play(f"⚠️ [FOUL OUT] {jersey}{player.display_name} committed foul #{foul_val} and is disqualified!")
            else:
                game.log_play(f"Personal foul on {jersey}{player.display_name} (Foul #{foul_val}).")

    elif action == 'volleyball_point':
        target_team_code = payload.get('team', 'team1')
        if target_team_code == 'team1':
            game.team1_score += 1
            game.volleyball_serving_team = game.team1
            t_name = game.team1.name
            t_score = game.team1_score
            opp_score = game.team2_score
        else:
            game.team2_score += 1
            game.volleyball_serving_team = game.team2
            t_name = game.team2.name
            t_score = game.team2_score
            opp_score = game.team1_score

        league = game.season.league if (game.season and game.season.league) else None
        target_pts = 15 if game.current_set >= 3 else 25
        cap = (league.volleyball_tiebreak_cap if game.current_set >= 3 else league.volleyball_set_cap) if league else (17 if game.current_set >= 3 else 27)

        is_set_win = (t_score >= target_pts and (t_score - opp_score) >= 2) or (cap and t_score >= cap)
        if is_set_win:
            winner_team = game.team1 if target_team_code == 'team1' else game.team2
            v_sets = list(game.volleyball_sets or [])
            v_sets.append({
                'set': game.current_set,
                'team1_score': game.team1_score,
                'team2_score': game.team2_score,
                'winner': winner_team.name,
                'winner_id': winner_team.id,
            })
            game.volleyball_sets = v_sets
            game.log_play(f"🏐 SET {game.current_set} FINAL: {winner_team.name} wins set {game.team1_score}-{game.team2_score}!")
            game.current_set += 1
            game.team1_score = 0
            game.team2_score = 0
        else:
            game.log_play(f"Point for {t_name} (Set {game.current_set}: {game.team1_score}-{game.team2_score}).")

    elif action == 'switch_serve':
        if game.volleyball_serving_team_id == game.team1_id:
            game.volleyball_serving_team = game.team2
        else:
            game.volleyball_serving_team = game.team1
        if game.season and game.season.league and game.season.league.sport.upper() == 'PICKLEBALL':
            if game.team1_score == 0 and game.team2_score == 0 and not game.pickleball_is_singles:
                game.pickleball_server_number = 2
            else:
                game.pickleball_server_number = 1
        game.log_play(f"Service to {game.volleyball_serving_team.name}.")

    elif action == 'pickleball_point':
        if not game.volleyball_serving_team_id:
            game.volleyball_serving_team = game.team2
        is_home = (game.volleyball_serving_team_id == game.team1_id)
        if is_home:
            game.team1_score += 1
            serving_score = game.team1_score
            receiving_score = game.team2_score
            serving_name = game.team1.name
        else:
            game.team2_score += 1
            serving_score = game.team2_score
            receiving_score = game.team1_score
            serving_name = game.team2.name

        if serving_score >= 11 and (serving_score - receiving_score) >= 2:
            sets = list(game.volleyball_sets or [])
            sets.append({
                'set': game.current_set,
                'home': game.team1_score,
                'away': game.team2_score,
                'winner': serving_name,
            })
            game.volleyball_sets = sets
            prev_set = game.current_set
            game.current_set += 1
            game.team1_score = 0
            game.team2_score = 0
            game.pickleball_server_number = 1 if game.pickleball_is_singles else 2
            game.log_play(
                f"🏓 GAME {prev_set} FINAL: {serving_name} wins {serving_score}-{receiving_score}! "
                f"Starting Game {game.current_set}."
            )
        else:
            call_str = (
                f"{serving_score} \u2013 {receiving_score}"
                if game.pickleball_is_singles
                else f"{serving_score} \u2013 {receiving_score} \u2013 {game.pickleball_server_number or 2}"
            )
            game.log_play(f"🏓 Point {serving_name}! Score call: {call_str}")

    elif action == 'pickleball_fault':
        if not game.volleyball_serving_team_id:
            game.volleyball_serving_team = game.team2
        if game.pickleball_is_singles or (game.pickleball_server_number or 2) >= 2:
            game.volleyball_serving_team = (
                game.team2 if game.volleyball_serving_team_id == game.team1_id else game.team1
            )
            game.pickleball_server_number = 1
            if game.pickleball_is_singles:
                game.log_play(f"🔄 Side Out! {game.volleyball_serving_team.name} serving.")
            else:
                game.log_play(f"🔄 Side Out! {game.volleyball_serving_team.name} serving (Server 1).")
        else:
            game.pickleball_server_number = 2
            game.log_play(f"🔄 Fault! {game.volleyball_serving_team.name} moves to Second Server (Server 2).")

    elif action == 'pickleball_toggle_format':
        game.pickleball_is_singles = not game.pickleball_is_singles
        if not game.pickleball_is_singles and game.team1_score == 0 and game.team2_score == 0:
            game.pickleball_server_number = 2
        mode_label = "Singles" if game.pickleball_is_singles else "Doubles"
        game.log_play(f"🏓 Switched to {mode_label}.")

    elif action == 'cornhole_submit_round':
        away_in = max(0, min(4, int(payload.get('away_in', 0) or 0)))
        away_on = max(0, min(4 - away_in, int(payload.get('away_on', 0) or 0)))
        home_in = max(0, min(4, int(payload.get('home_in', 0) or 0)))
        home_on = max(0, min(4 - home_in, int(payload.get('home_on', 0) or 0)))

        away_pts = away_in * 3 + away_on
        home_pts = home_in * 3 + home_on
        diff = away_pts - home_pts
        round_num = game.current_inning or 1

        if diff > 0:
            game.team2_score += diff
            game.volleyball_serving_team = game.team2
            bust_msg = ""
            if game.cornhole_bust_to_15 and game.team2_score > 21:
                game.team2_score = 15
                bust_msg = " 💥 BUST! Reset to 15."
            game.log_play(
                f"🎯 Round {round_num}: {game.team2.name} +{diff} ({away_pts} vs {home_pts} | "
                f"Away {away_in}in/{away_on}on, Home {home_in}in/{home_on}on).{bust_msg}"
            )
        elif diff < 0:
            pts = -diff
            game.team1_score += pts
            game.volleyball_serving_team = game.team1
            bust_msg = ""
            if game.cornhole_bust_to_15 and game.team1_score > 21:
                game.team1_score = 15
                bust_msg = " 💥 BUST! Reset to 15."
            game.log_play(
                f"🎯 Round {round_num}: {game.team1.name} +{pts} ({home_pts} vs {away_pts} | "
                f"Away {away_in}in/{away_on}on, Home {home_in}in/{home_on}on).{bust_msg}"
            )
        else:
            game.log_play(
                f"🎯 Round {round_num}: Wash — 0 pts ({away_pts}-{home_pts})."
            )
        game.current_inning = round_num + 1

    elif action == 'cornhole_toggle_bust':
        game.cornhole_bust_to_15 = not game.cornhole_bust_to_15
        rule_lbl = "Bust to 15 (>21 resets to 15)" if game.cornhole_bust_to_15 else "Standard 21+"
        game.log_play(f"🎯 Cornhole Rule: {rule_lbl}.")

    elif action == 'flag_dispute':
        notes = payload.get('notes', 'Rule interpretation disputed by coach')
        game.log_score_event(
            game.active_scorer or None,
            'rule_protest',
            f"Rule Protest: {notes} | Inn/Period {game.current_inning} ({game.inning_half}), Score {game.team1_score}-{game.team2_score}"
        )
        game.log_play(f"⚖️ [RULE PROTEST] {notes}")

    elif action == 'record_forfeit':
        winner_id = payload.get('winner_id')
        winner_team = game.team1 if str(winner_id) == str(game.team1_id) else game.team2
        notes = payload.get('notes', 'Official forfeit recorded by scorekeeper')
        game.record_forfeit(winning_team=winner_team, recording_user=game.active_scorer, notes=notes)

    elif action == 'mark_final':
        game.status = 'completed'
        game.log_play(f"FINAL SCORE: {game.team1.name} {game.team1_score}, {game.team2.name} {game.team2_score}")

        webhook = (game.season.discord_webhook_url if game.season else '') or (game.season.league.discord_webhook_url if game.season and game.season.league else '')
        if webhook and not getattr(game, 'is_practice', False):
            winner_str = f"Winner: {game.winner.name}" if game.winner else "Result: Tie"
            send_discord_notification(
                webhook_url=webhook,
                title=f"Final Score: {game.team1.name} vs {game.team2.name}",
                description=f"**{game.team1.name} {game.team1_score}**  —  **{game.team2_score} {game.team2.name}**\n{winner_str}",
                color=0x15803d
            )

    elif action == 'toggle_attendance':
        entry_id = payload.get('entry_id')
        entry = GameLineupEntry.objects.filter(id=entry_id, game=game).first()
        if entry:
            entry.is_present = not entry.is_present
            entry.save(update_fields=['is_present'])
            if not entry.is_present and game.current_batter_id == entry.player_id:
                game.advance_to_next_batter()

    elif action == 'substitute_player':
        out_entry_id = payload.get('out_entry_id')
        in_entry_id = payload.get('in_entry_id')
        out_entry = GameLineupEntry.objects.filter(id=out_entry_id, game=game).first()
        in_entry = GameLineupEntry.objects.filter(id=in_entry_id, game=game).first()
        if out_entry and in_entry and out_entry.team_id == in_entry.team_id:
            out_order = out_entry.batting_order
            out_pos = out_entry.field_position
            in_order = in_entry.batting_order

            # Move out_entry to temporary high slot to avoid unique constraint collision
            out_entry.batting_order = 10000 + out_entry.id
            out_entry.is_present = False
            out_entry.save(update_fields=['batting_order', 'is_present'])

            in_entry.batting_order = out_order
            in_entry.field_position = out_pos
            in_entry.is_present = True
            in_entry.save(update_fields=['batting_order', 'field_position', 'is_present'])

            out_entry.batting_order = in_order
            out_entry.field_position = "Bench"
            out_entry.save(update_fields=['batting_order', 'field_position'])

            if game.current_batter_id == out_entry.player_id:
                game.current_batter = in_entry.player

            jersey_out = f"#{out_entry.player.jersey_number} " if out_entry.player.jersey_number else ""
            jersey_in = f"#{in_entry.player.jersey_number} " if in_entry.player.jersey_number else ""
            game.log_play(f"[SUB] Inning {game.current_inning}: {jersey_in}{in_entry.player.display_name} in for {jersey_out}{out_entry.player.display_name} (Spot #{out_order}).")

    elif action == 'move_lineup':
        entry_id = payload.get('entry_id')
        direction = payload.get('direction', 'up')
        entry = GameLineupEntry.objects.filter(id=entry_id, game=game).first()
        if entry:
            siblings = list(GameLineupEntry.objects.filter(game=game, team=entry.team).order_by('batting_order', 'id'))
            idx = next((i for i, e in enumerate(siblings) if e.id == entry.id), None)
            if idx is not None:
                swap_idx = idx - 1 if direction == 'up' else idx + 1
                if 0 <= swap_idx < len(siblings):
                    # Offset to temporary orders to avoid unique_together collision
                    for i, item in enumerate(siblings):
                        item.batting_order = 10000 + i
                        item.save(update_fields=['batting_order'])
                    siblings[idx], siblings[swap_idx] = siblings[swap_idx], siblings[idx]
                    for new_order, item in enumerate(siblings, start=1):
                        item.batting_order = new_order
                        item.save(update_fields=['batting_order'])

    return trigger_walkup


def apply_scoring_action(game: Game, action: str, payload: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
    """
    High-level entrypoint for scoring:
    - Automatically manages 10-state undo stack
    - Executes undo if requested
    - Enforces count termination resets
    - Executes action state transitions
    - Enforces tiered mercy rules
    - Saves game and returns (trigger_walkup, serialized_state)
    """
    if action == 'undo':
        undone = game.pop_snapshot()
        if undone:
            game.save()
            return False, serialize_game_state(game)
        else:
            return False, serialize_game_state(game)

    # Push state to undo stack before mutating
    game.push_snapshot()
    game._stat_deltas = []

    # Reset batter count on plate-appearance ending actions
    if action in COUNT_TERMINATING_ACTIONS:
        game.reset_batter_count()

    trigger_walkup = apply_dugout_action_internal(game, action, payload)
    if game._stat_deltas and game.play_by_play_snapshots:
        game.play_by_play_snapshots[-1]['stat_deltas'] = list(game._stat_deltas)

    # Automated Tiered Mercy Rule Check
    if action in (
        'single', 'double', 'triple', 'homerun', 'walk', 'run_plus',
        'reached_on_error', 'sacrifice_fly', 'flag_touchdown', 'flag_pat',
        'flag_pick_six', 'flag_safety',
    ):
        game.check_mercy_rule()

    game.save()
    return trigger_walkup, serialize_game_state(game)


def _ensure_practice_roster(team: Team, side: str) -> None:
    """Attach inactive dummy players to a practice team so lineups and Next Batter work."""
    if team.players.exists():
        return
    rosters = {
        'home': [
            ('Josh', 'Peterson', 12),
            ('Caleb', 'Brooks', 34),
            ('Paul', 'Andrews', 99),
            ('Mike', 'Taylor', 8),
            ('Sarah', 'Jenkins', 15),
            ('Luke', 'Vance', 22),
        ],
        'away': [
            ('Micah', 'Thompson', 3),
            ('David', 'Miller', 23),
            ('Sam', 'Wilson', 17),
            ('Noah', 'Grant', 11),
            ('Hannah', 'Reed', 7),
            ('Caleb', 'Stone', 42),
        ],
    }
    User = get_user_model()
    players_to_add = []
    for idx, (first_name, last_name, jersey) in enumerate(rosters.get(side, []), start=1):
        username = f"practice_{side}_{idx}"
        player, _ = User.objects.get_or_create(
            username=username,
            defaults={
                'email': f"{username}@practice.sportsball.local",
                'first_name': first_name,
                'last_name': last_name,
                'jersey_number': jersey,
                'role': 'player',
                'is_active': False,
                'waiver_signed': True,
            },
        )
        players_to_add.append(player)
    if players_to_add:
        team.players.add(*players_to_add)


def get_or_create_practice_game(user, sport: str, reset: bool = False) -> Game:
    """Return an isolated per-user, per-sport practice Game backed by the real scoring engine."""
    valid_sports = dict(League.SPORT_CHOICES)
    if sport not in valid_sports or sport == 'other':
        sport = 'softball'

    league = League.objects.filter(is_practice=True, sport=sport).first()
    if not league:
        league = League.objects.create(
            name=f"Practice Sandbox ({valid_sports[sport]})",
            sport=sport,
            admin=user,
            is_active=False,
            is_practice=True,
        )

    season = Season.objects.filter(league=league).first()
    if not season:
        season = Season.objects.create(
            league=league,
            name="Practice Sandbox Season",
            start_date=date.today(),
            end_date=date.today() + timedelta(days=365),
            current=False,
        )

    home_team = Team.objects.filter(season=season, name="Grace Fellowship (Home)").first()
    if not home_team:
        home_team = Team.objects.create(
            name="Grace Fellowship (Home)",
            league=league,
            season=season,
            captain=league.admin,
            dues_paid=True,
        )

    away_team = Team.objects.filter(season=season, name="Calvary Lions (Away)").first()
    if not away_team:
        away_team = Team.objects.create(
            name="Calvary Lions (Away)",
            league=league,
            season=season,
            captain=league.admin,
            dues_paid=True,
        )

    _ensure_practice_roster(home_team, 'home')
    _ensure_practice_roster(away_team, 'away')

    game = Game.objects.filter(
        is_practice=True,
        season=season,
        active_scorer=user,
    ).select_related('season__league', 'team1', 'team2', 'current_batter', 'active_scorer').first()

    created = False
    if not game:
        created = True
        game = Game.objects.create(
            season=season,
            team1=home_team,
            team2=away_team,
            date=timezone.now(),
            location="Practice Field",
            status='in_progress',
            is_practice=True,
            active_scorer=user,
        )

    if created or reset:
        start_yd = 5 if (league.flag_field_length or 60) <= 50 else 10
        game.status = 'in_progress'
        game.team1_score = 0
        game.team2_score = 0
        game.team1_hits = 0
        game.team2_hits = 0
        game.team1_over_fence_hrs = 0
        game.team2_over_fence_hrs = 0
        game.outs = 0
        game.current_inning = 1
        game.inning_half = 'top'
        game.current_half_runs = 0
        _clear_bases(game)
        game.last_out_team1 = None
        game.last_out_team2 = None
        game.reset_batter_count()
        game.team1_fouls = 0
        game.team2_fouls = 0
        game.team1_timeouts_remaining = 3
        game.team2_timeouts_remaining = 3
        game.current_set = 1
        game.volleyball_sets = []
        game.volleyball_serving_team = away_team if sport in ('pickleball', 'cornhole') else None
        game.pickleball_server_number = 2
        game.pickleball_is_singles = False
        game.cornhole_bust_to_15 = False
        game.flag_down = 1
        game.flag_yardline = start_yd
        game.flag_pat_pending = False
        game.flag_pat_team = ''
        game.clock_seconds_remaining = 1800 if sport == 'soccer' else 1200
        game.clock_running = False
        game.clock_last_started_at = None
        game.play_by_play = []
        game.play_by_play_snapshots = []
        game.is_forfeit = False
        game.forfeit_winner = None
        game.played_under_protest = False
        game.protest_resolved = False
        game.score_confirmed = False
        game.acquire_scorer_lock(user)
        game.save()
        if reset:
            game.lineup_entries.all().delete()
            game.team1_batter_index = 0
            game.team2_batter_index = 0
            game.current_batter = None
            game.save(update_fields=['team1_batter_index', 'team2_batter_index', 'current_batter'])
    else:
        game.acquire_scorer_lock(user)
        game.save(update_fields=['active_scorer', 'active_scorer_expires_at'])

    game.ensure_lineups_initialized()
    if league.is_diamond_sport and not game.current_batter:
        game.advance_to_next_batter()
        game.save(update_fields=['current_batter', 'team1_batter_index', 'team2_batter_index'])

    return game
