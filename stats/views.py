"""
Views for player and team statistical leaderboards across seasons and categories.
"""

from __future__ import annotations
from django.views.generic import View
from django.shortcuts import render
from django.db.models import Sum, Count
from .models import PlayerGameStat, SPORT_DEFAULT_CATEGORIES
from leagues.models import Season, League


class LeaderboardView(View):
    """Player statistical leaderboard showing all sport metrics by sport and season."""

    def get(self, request):
        selected_sport = request.GET.get('sport', '').strip()
        season_id = request.GET.get('season', '').strip()
        sort_category = request.GET.get('category', '').strip()

        all_seasons = Season.objects.select_related('league').order_by('-start_date', '-id')
        sport_labels = dict(League.SPORT_CHOICES)
        present_sports = set(all_seasons.values_list('league__sport', flat=True))
        available_sports = [
            (code, label)
            for code, label in League.SPORT_CHOICES
            if code in present_sports
        ]
        for extra_code in sorted(present_sports - set(sport_labels)):
            available_sports.append((extra_code, extra_code.replace('_', ' ').title()))

        candidate_season = None
        if season_id.isdigit():
            candidate_season = all_seasons.filter(id=int(season_id)).first()

        if selected_sport:
            if candidate_season and candidate_season.league.sport == selected_sport:
                selected_season = candidate_season
            else:
                selected_season = (
                    all_seasons.filter(league__sport=selected_sport, current=True).first()
                    or all_seasons.filter(league__sport=selected_sport).first()
                )
        elif candidate_season:
            selected_season = candidate_season
            selected_sport = candidate_season.league.sport
        else:
            selected_season = all_seasons.filter(current=True).first() or all_seasons.first()
            if selected_season:
                selected_sport = selected_season.league.sport

        seasons = all_seasons.filter(league__sport=selected_sport) if selected_sport else all_seasons

        stats_qs = PlayerGameStat.objects.select_related('player__church', 'team', 'game__season')
        if selected_season:
            stats_qs = stats_qs.filter(game__season=selected_season)
        elif selected_sport:
            stats_qs = stats_qs.filter(game__season__league__sport=selected_sport)

        metric_columns = []
        seen_categories = set()
        if selected_season:
            sport_key = selected_season.league.sport
            for cat_name, abbr in SPORT_DEFAULT_CATEGORIES.get(sport_key, SPORT_DEFAULT_CATEGORIES['other']):
                metric_columns.append({'name': cat_name, 'abbr': abbr})
                seen_categories.add(cat_name)

        extra_categories = sorted(
            {
                cat for cat in stats_qs.order_by().values_list('category', flat=True).distinct()
                if cat and cat not in seen_categories
            }
        )
        for cat_name in extra_categories:
            metric_columns.append({'name': cat_name, 'abbr': cat_name})
            seen_categories.add(cat_name)

        gp_rows = (
            stats_qs.values('player__id', 'team__id')
            .annotate(games_played=Count('game', distinct=True))
        )
        gp_map = {(r['player__id'], r['team__id']): r['games_played'] for r in gp_rows}

        stat_rows = (
            stats_qs.values(
                'player__id',
                'player__username',
                'player__first_name',
                'player__last_name',
                'player__church__name',
                'team__id',
                'team__name',
                'category',
            )
            .annotate(total_value=Sum('value'))
        )

        player_map = {}
        for row in stat_rows:
            key = (row['player__id'], row['team__id'])
            if key not in player_map:
                full_name = f"{row['player__first_name'] or ''} {row['player__last_name'] or ''}".strip()
                player_map[key] = {
                    'player_id': row['player__id'],
                    'player_name': full_name or row['player__username'],
                    'team_id': row['team__id'],
                    'team_name': row['team__name'],
                    'church_name': row['player__church__name'],
                    'games_played': gp_map.get(key, 0),
                    'totals': {},
                }
            player_map[key]['totals'][row['category']] = row['total_value'] or 0

        leaders = []
        for entry in player_map.values():
            totals = entry['totals']
            entry['metric_values'] = [totals.get(col['name'], 0) for col in metric_columns]
            leaders.append(entry)

        col_names = [col['name'] for col in metric_columns]
        sort_idx = col_names.index(sort_category) if sort_category in col_names else 0
        if metric_columns:
            leaders.sort(
                key=lambda item: (-item['metric_values'][sort_idx], -item['games_played'], item['player_name'].lower())
            )
        else:
            leaders.sort(key=lambda item: (-item['games_played'], item['player_name'].lower()))

        return render(request, 'stats/leaderboard.html', {
            'available_sports': available_sports,
            'selected_sport': selected_sport,
            'seasons': seasons,
            'selected_season': selected_season,
            'metric_columns': metric_columns,
            'leaders': leaders,
        })


leaderboard = LeaderboardView.as_view()
