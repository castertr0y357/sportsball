from datetime import timedelta
from django.conf import settings
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone
from core.models import Announcement, SystemSetting


def announcement_alerts(request):
    """Context processor providing new/recent announcement count for sidebar alert badges."""
    if not request.user.is_authenticated:
        return {'new_announcements_count': 0}

    cutoff = timezone.now() - timedelta(days=7)
    recent_count = Announcement.objects.filter(created_at__gte=cutoff).count()
    return {
        'new_announcements_count': recent_count,
    }


def _get_topbar_flydown_data():
    """Fetch live games, recent completed games, and venue conditions for the global topbar flydown."""
    data = {
        'topbar_live_games': [],
        'topbar_recent_games': [],
        'topbar_venues': [],
        'topbar_venues_alert_count': 0,
    }
    try:
        from leagues.models import Game, LeagueVenue

        data['topbar_live_games'] = list(
            Game.objects.filter(status='in_progress', is_practice=False)
            .select_related('team1', 'team2', 'season__league', 'venue')
            .order_by('-date')[:10]
        )
        data['topbar_recent_games'] = list(
            Game.objects.filter(status='completed', is_practice=False)
            .select_related('team1', 'team2', 'season__league')
            .order_by('-date')[:8]
        )
        venues = list(
            LeagueVenue.objects.filter(league__is_active=True)
            .select_related('league')
            .order_by('name')[:12]
        )
        data['topbar_venues'] = venues
        data['topbar_venues_alert_count'] = sum(1 for v in venues if v.status != 'open')
    except Exception:
        pass
    return data


def emergency_banner(request):
    """Context processor providing global site settings, active emergency banners, and topbar flydown data."""
    show_dev = getattr(settings, 'SHOW_DEV_TEST_ACCOUNTS', False)
    setting = None
    flydown = _get_topbar_flydown_data()
    try:
        setting = SystemSetting.get_settings()
        if setting.banner_active and setting.banner_message:
            return {
                **flydown,
                'site_settings': setting,
                'show_dev_test_accounts': show_dev,
                'active_banner': {
                    'title': setting.banner_message,
                    'link': setting.banner_link,
                    'type': 'system',
                }
            }
        announcement_banner = Announcement.objects.filter(is_banner=True, banner_active=True).order_by('-created_at').first()
        if announcement_banner:
            return {
                **flydown,
                'site_settings': setting,
                'show_dev_test_accounts': show_dev,
                'active_banner': {
                    'title': announcement_banner.title,
                    'link': f"/announcements/{announcement_banner.pk}/",
                    'type': 'announcement',
                    'league': announcement_banner.league,
                }
            }
    except Exception:
        pass
    return {**flydown, 'site_settings': setting, 'show_dev_test_accounts': show_dev, 'active_banner': None}


def action_center(request):
    """Context processor providing live pending action items for authenticated users."""
    user = getattr(request, 'user', None)
    if not user or not user.is_authenticated:
        return {'action_center_items': [], 'action_center_count': 0}

    items = []
    try:
        from leagues.models import Game, GameSportsmanshipRating, SeasonRegistration

        cutoff = timezone.now() - timedelta(days=30)
        recent_completed = list(
            Game.objects.filter(status='completed', date__gte=cutoff)
            .filter(
                Q(team1__captain=user)
                | Q(team2__captain=user)
                | Q(official_assignments__official=user)
            )
            .select_related('team1', 'team2')
            .prefetch_related('official_assignments')
            .distinct()
            .order_by('-date')[:12]
        )
        if recent_completed:
            rated_pairs = set(
                GameSportsmanshipRating.objects.filter(
                    evaluator=user,
                    game_id__in=[g.id for g in recent_completed],
                ).values_list('game_id', 'rated_team_id')
            )
            for g in recent_completed:
                is_assigned = any(a.official_id == user.id for a in g.official_assignments.all())
                if is_assigned:
                    needed = [g.team1, g.team2]
                else:
                    needed = []
                    if g.team1.captain_id == user.id:
                        needed.append(g.team2)
                    if g.team2.captain_id == user.id:
                        needed.append(g.team1)
                missing = [t for t in needed if (g.id, t.id) not in rated_pairs]
                if missing:
                    items.append({
                        'category': 'sportsmanship',
                        'icon': '🤝',
                        'title': f"Rate Sportsmanship: {g.team1.name} vs {g.team2.name}",
                        'subtitle': f"Evaluate {', '.join(t.name for t in missing)}",
                        'url': f"{reverse('game_detail', args=[g.id])}?open_sportsmanship=1",
                    })

        pending_scores_qs = Game.objects.filter(status='pending_confirmation').exclude(score_submitted_by=user)
        if not user.is_overall_commissioner:
            pending_scores_qs = pending_scores_qs.filter(
                Q(team1__captain=user)
                | Q(team2__captain=user)
                | Q(official_assignments__official=user)
                | Q(season__league__admin=user)
            )
        for g in pending_scores_qs.select_related('team1', 'team2').distinct().order_by('-date')[:6]:
            items.append({
                'category': 'score',
                'icon': '⚠️',
                'title': f"Confirm Score: {g.team1.name} vs {g.team2.name}",
                'subtitle': f"Reported {g.team1_score}-{g.team2_score} awaits confirmation",
                'url': reverse('game_detail', args=[g.id]),
            })

        is_any_commish = (
            user.is_overall_commissioner
            or getattr(user, 'role', '') == 'league_admin'
            or user.role_assignments.filter(role__in=['league_admin', 'committee'], is_active=True).exists()
        )
        if is_any_commish:
            review_qs = Game.objects.filter(
                Q(status='disputed') | Q(played_under_protest=True, protest_resolved=False)
            )
            if not user.is_overall_commissioner:
                review_qs = review_qs.filter(
                    Q(season__league__admin=user)
                    | Q(
                        season__league__role_assignments__user=user,
                        season__league__role_assignments__role__in=['league_admin', 'committee'],
                        season__league__role_assignments__is_active=True,
                    )
                )
            for g in review_qs.select_related('team1', 'team2').distinct().order_by('-date')[:8]:
                label = (
                    "Under Protest"
                    if (g.played_under_protest and not g.protest_resolved and g.status != 'disputed')
                    else (g.get_dispute_category_display() or "Match Dispute")
                )
                items.append({
                    'category': 'dispute',
                    'icon': '🚩' if g.played_under_protest else '⚠️',
                    'title': f"{label}: {g.team1.name} vs {g.team2.name}",
                    'subtitle': "Commissioner review & ruling required",
                    'url': reverse('game_detail', args=[g.id]),
                })

        if not getattr(user, 'waiver_signed', True):
            items.append({
                'category': 'waiver',
                'icon': '✍️',
                'title': 'Sign Liability Waiver & Covenant',
                'subtitle': 'Required prior to participating in league play',
                'url': reverse('sign_waiver'),
            })

        unpaid_regs = (
            SeasonRegistration.objects.filter(
                player=user,
                dues_paid=False,
                season__current=True,
                season__registration_fee__gt=0,
            )
            .exclude(status='rejected')
            .select_related('season')
            .order_by('-created_at')[:5]
        )
        for reg in unpaid_regs:
            items.append({
                'category': 'dues',
                'icon': '💳',
                'title': f"Pay Season Dues: {reg.season.name}",
                'subtitle': f"${reg.season.registration_fee} balance due",
                'url': reverse('season_detail', args=[reg.season_id]),
            })
    except Exception:
        pass

    return {
        'action_center_items': items,
        'action_center_count': len(items),
    }
