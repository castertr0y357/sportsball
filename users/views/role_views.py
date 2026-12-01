from __future__ import annotations
import json
from datetime import date
from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin
from django.db.models import Q
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.generic import View

from core.models import Church
from leagues.models import League, Season, Team, SeasonRegistration
from users.models import CustomUser, UserRoleAssignment


def _managed_leagues_for_user(user):
    if user.is_overall_commissioner:
        return League.objects.all().order_by('name')
    return League.objects.filter(
        Q(admin=user) |
        Q(role_assignments__user=user, role_assignments__role='league_admin', role_assignments__is_active=True)
    ).distinct().order_by('name')


def _managed_churches_for_user(user):
    if user.is_overall_commissioner or user.is_league_admin or user.leagues.exists():
        return Church.objects.all().order_by('name')
    q = Q(commissioner=user) | Q(
        role_assignments__user=user,
        role_assignments__role='church_admin',
        role_assignments__is_active=True,
    )
    if user.church_id and user.role == 'church_admin':
        q |= Q(id=user.church_id)
    return Church.objects.filter(q).distinct().order_by('name')


def _is_league_or_overall_commish(user) -> bool:
    return bool(user.is_overall_commissioner or user.is_league_admin or user.leagues.exists())


class CommissionerRequiredMixin(LoginRequiredMixin, UserPassesTestMixin):
    """Restricts role management to Overall, League, and Organization Commissioners."""

    def test_func(self):
        user = self.request.user
        return user.is_authenticated and (
            user.is_overall_commissioner
            or user.is_league_admin
            or user.leagues.exists()
            or user.is_church_commissioner
        )


class ManageRolesView(CommissionerRequiredMixin, View):
    """Filterable, hierarchically sorted user directory for managing scoped roles."""

    def get(self, request):
        user = request.user
        today = timezone.localdate()
        is_overall = user.is_overall_commissioner
        is_league_commish = _is_league_or_overall_commish(user)

        managed_leagues = _managed_leagues_for_user(user) if is_league_commish else League.objects.all().order_by('name')
        managed_churches = _managed_churches_for_user(user)

        # Active/upcoming seasons only
        seasons_qs = Season.objects.filter(
            Q(current=True) | Q(end_date__gte=today)
        ).select_related('league').order_by('league__name', '-current', 'start_date')
        if not is_overall and is_league_commish:
            seasons_qs = seasons_qs.filter(league__in=managed_leagues)

        # Teams in active/upcoming seasons
        teams_qs = Team.objects.filter(season__in=seasons_qs).select_related('league', 'season', 'church').order_by('name')
        if not is_league_commish:
            teams_qs = teams_qs.filter(church__in=managed_churches)

        # Role choices by authority level
        if is_overall:
            role_choices = UserRoleAssignment.ROLE_CHOICES
        elif is_league_commish:
            role_choices = [
                (val, label) for val, label in UserRoleAssignment.ROLE_CHOICES
                if val not in ('committee', 'league_admin')
            ]
        else:
            role_choices = [
                (val, label) for val, label in UserRoleAssignment.ROLE_CHOICES
                if val in ('coach', 'assistant_coach')
            ]

        # Base user queryset scoped by commissioner authority
        users_qs = CustomUser.objects.filter(is_active=True).select_related('church').prefetch_related(
            'managed_churches',
            'teams__season__league',
            'captained_teams__season__league',
            'role_assignments__league',
            'role_assignments__season',
            'role_assignments__team',
            'role_assignments__church',
        )
        if not is_league_commish:
            users_qs = users_qs.filter(Q(church__in=managed_churches) | Q(id=user.id)).distinct()

        # Filters from query params
        q = (request.GET.get('q') or '').strip()
        church_filter = (request.GET.get('church_id') or '').strip()
        league_filter = (request.GET.get('league_id') or '').strip()

        if q:
            users_qs = users_qs.filter(
                Q(first_name__icontains=q) |
                Q(last_name__icontains=q) |
                Q(email__icontains=q) |
                Q(username__icontains=q)
            )
        if church_filter and church_filter.isdigit():
            users_qs = users_qs.filter(church_id=int(church_filter))
        if league_filter and league_filter.isdigit():
            lid = int(league_filter)
            users_qs = users_qs.filter(
                Q(teams__league_id=lid) |
                Q(captained_teams__league_id=lid) |
                Q(role_assignments__league_id=lid, role_assignments__is_active=True) |
                Q(season_registrations__season__league_id=lid)
            ).distinct()

        active_season_ids = set(seasons_qs.values_list('id', flat=True))
        managed_league_ids = set(managed_leagues.values_list('id', flat=True))
        managed_church_ids = set(managed_churches.values_list('id', flat=True))

        user_rows = []
        for u in users_qs:
            valid_assignments = [
                a for a in u.role_assignments.all()
                if a.is_currently_valid(as_of=today)
            ]
            active_captained = [
                t for t in u.captained_teams.all()
                if t.season_id in active_season_ids
            ]
            active_teams = [
                t for t in u.teams.all()
                if t.season_id in active_season_ids
            ]
            league_ids = set()
            for t in active_teams + active_captained:
                if t.league_id:
                    league_ids.add(str(t.league_id))
            for a in valid_assignments:
                lid = a.league_id or (a.season.league_id if a.season_id else None) or (a.team.league_id if a.team_id else None)
                if lid:
                    league_ids.add(str(lid))
            active_teams_payload = [
                {
                    'id': t.id,
                    'name': t.name,
                    'season': t.season.name if t.season_id else '',
                    'league_id': t.league_id,
                }
                for t in active_teams
            ]
            managed_orgs = list(u.managed_churches.all())
            is_org_commish = bool(managed_orgs) or u.role == 'church_admin' or any(
                a.role == 'church_admin' for a in valid_assignments
            )
            is_top_commish = (
                u.role in ('admin', 'committee', 'league_admin') or
                u.is_superuser or
                any(a.role in ('league_admin', 'committee') for a in valid_assignments)
            )
            is_coach_or_cap = bool(active_captained) or u.role == 'coach' or any(
                a.role in ('coach', 'assistant_coach') for a in valid_assignments
            )
            is_official = u.role == 'referee' or any(
                a.role in ('referee', 'scorekeeper') for a in valid_assignments
            )

            if is_top_commish:
                rank = 0
            elif is_org_commish:
                rank = 1
            elif is_coach_or_cap:
                rank = 2
            elif is_official:
                rank = 3
            else:
                rank = 4

            # Annotate whether the current viewer can revoke each assignment
            assignment_items = []
            for a in valid_assignments:
                can_revoke = False
                if is_overall:
                    can_revoke = True
                elif is_league_commish:
                    eff_lid = a.league_id or (a.season.league_id if a.season_id else None) or (a.team.league_id if a.team_id else None)
                    can_revoke = eff_lid in managed_league_ids
                else:
                    eff_cid = a.church_id or (a.team.church_id if a.team_id else None)
                    can_revoke = a.role in ('coach', 'assistant_coach') and eff_cid in managed_church_ids
                assignment_items.append({'obj': a, 'can_revoke': can_revoke})

            user_rows.append({
                'user': u,
                'rank': rank,
                'is_top_commish': is_top_commish,
                'is_org_commish': is_org_commish,
                'managed_orgs': managed_orgs,
                'active_captained': active_captained,
                'active_teams': active_teams,
                'active_teams_json': json.dumps(active_teams_payload),
                'league_ids_csv': ','.join(sorted(league_ids)),
                'assignments': assignment_items,
            })

        # Sort hierarchically: Commissioners -> Org Commissioners -> Captains/Coaches -> Officials -> Players
        user_rows.sort(key=lambda r: (
            r['rank'],
            (r['user'].church.name.lower() if r['user'].church_id else 'zzz'),
            (r['user'].last_name or '').lower(),
            (r['user'].first_name or '').lower(),
            r['user'].username.lower(),
        ))

        seasons_data = [
            {
                'id': s.id,
                'name': s.name,
                'league_id': s.league_id,
                'league_name': s.league.name,
                'sport': s.league.get_sport_display(),
            }
            for s in seasons_qs
        ]
        teams_data = [
            {
                'id': t.id,
                'name': t.name,
                'league_id': t.league_id,
                'season_id': t.season_id,
                'church_id': t.church_id,
                'church_name': t.church.name if t.church_id else 'Independent',
            }
            for t in teams_qs
        ]

        return render(request, 'users/manage_roles.html', {
            'user_rows': user_rows,
            'role_choices': role_choices,
            'leagues_list': managed_leagues,
            'all_leagues_filter': League.objects.order_by('name'),
            'churches_list': managed_churches,
            'seasons_json': json.dumps(seasons_data),
            'teams_json': json.dumps(teams_data),
            'is_league_or_overall': is_league_commish,
            'filters': {
                'q': q,
                'church_id': church_filter,
                'league_id': league_filter,
            },
        })


class GrantRoleView(CommissionerRequiredMixin, View):
    """Grants a new scoped, season-aware role assignment with org/league delegation guards."""

    def post(self, request):
        target_user = get_object_or_404(CustomUser, id=request.POST.get('user_id'))
        role = (request.POST.get('role') or '').strip()
        valid_roles = {val for val, _ in UserRoleAssignment.ROLE_CHOICES}
        if role not in valid_roles:
            messages.error(request, "Invalid role selected.")
            return redirect('manage_roles')

        league_id = request.POST.get('league_id') or None
        season_id = request.POST.get('season_id') or None
        team_id = request.POST.get('team_id') or None
        church_id = request.POST.get('church_id') or None
        expires_raw = (request.POST.get('expires_at') or '').strip()
        allow_cross_org = request.POST.get('allow_cross_org') in ('on', 'true', '1')

        team = Team.objects.select_related('season__league', 'church').filter(id=team_id).first() if team_id else None
        season = Season.objects.select_related('league').filter(id=season_id).first() if season_id else (team.season if team else None)
        league = League.objects.filter(id=league_id).first() if league_id else (season.league if season else (team.league if team else None))
        church = Church.objects.filter(id=church_id).first() if church_id else (team.church if team else target_user.church)

        expires_at = None
        if expires_raw:
            try:
                expires_at = date.fromisoformat(expires_raw)
            except ValueError:
                messages.error(request, "Invalid expiration date format.")
                return redirect('manage_roles')

        is_overall = request.user.is_overall_commissioner
        is_league_commish = _is_league_or_overall_commish(request.user)

        if not is_league_commish:
            # Organization Commissioner delegation rules
            if role not in ('coach', 'assistant_coach'):
                return HttpResponseForbidden("Organization Commissioners may only assign Head Coach / Captain or Assistant Coach roles.")
            managed_church_ids = set(_managed_churches_for_user(request.user).values_list('id', flat=True))
            if target_user.id != request.user.id and target_user.church_id not in managed_church_ids:
                return HttpResponseForbidden("You can only assign roles to members of your own organization.")
            if not team or team.church_id not in managed_church_ids:
                return HttpResponseForbidden("You can only assign captains or coaches to teams belonging to your organization.")
        elif not is_overall:
            # League Commissioner delegation rules
            if role in ('committee', 'league_admin'):
                return HttpResponseForbidden("Only Overall Commissioners may grant League Commissioner or Committee roles.")
            managed_ids = set(_managed_leagues_for_user(request.user).values_list('id', flat=True))
            if not league or league.id not in managed_ids:
                return HttpResponseForbidden("You can only grant roles within leagues you administer.")
            if team and target_user.church_id and team.church_id != target_user.church_id and not allow_cross_org:
                return HttpResponseForbidden("Team belongs to a different organization than the user. Check 'Allow cross-organization assignment' to override.")
        else:
            # Overall Commissioner safety guard against accidental cross-org assignment
            if team and target_user.church_id and team.church_id != target_user.church_id and not allow_cross_org:
                return HttpResponseForbidden("Team belongs to a different organization than the user. Check 'Allow cross-organization assignment' to override.")

        # Duplicate guard
        dup_exists = any(
            a.is_currently_valid()
            for a in UserRoleAssignment.objects.filter(
                user=target_user,
                role=role,
                league=league,
                season=season,
                team=team,
                church=church,
                is_active=True,
            )
        )
        if dup_exists:
            messages.warning(request, f"{target_user.display_name} already has that active role assignment.")
            return redirect('manage_roles')

        UserRoleAssignment.objects.create(
            user=target_user,
            role=role,
            league=league,
            season=season,
            team=team,
            church=church,
            expires_at=expires_at,
            granted_by=request.user,
            is_active=True,
        )

        # Keep Team.captain in sync when granting Head Coach / Captain for a team
        if role == 'coach' and team:
            team.captain = target_user
            team.save(update_fields=['captain'])

        messages.success(request, f"Granted {dict(UserRoleAssignment.ROLE_CHOICES)[role]} to {target_user.display_name}.")
        return redirect('manage_roles')


class RevokeRoleView(CommissionerRequiredMixin, View):
    """Revokes an existing scoped role assignment."""

    def post(self, request, assignment_id: int):
        assignment = get_object_or_404(UserRoleAssignment, id=assignment_id)
        is_overall = request.user.is_overall_commissioner
        is_league_commish = _is_league_or_overall_commish(request.user)

        if not is_league_commish:
            managed_church_ids = set(_managed_churches_for_user(request.user).values_list('id', flat=True))
            eff_cid = assignment.church_id or (assignment.team.church_id if assignment.team_id else None)
            if assignment.role not in ('coach', 'assistant_coach') or eff_cid not in managed_church_ids:
                return HttpResponseForbidden("You can only revoke coaching roles within your own organization.")
        elif not is_overall:
            managed_ids = set(_managed_leagues_for_user(request.user).values_list('id', flat=True))
            eff_league_id = (
                assignment.league_id
                or (assignment.season.league_id if assignment.season_id else None)
                or (assignment.team.league_id if assignment.team_id else None)
            )
            if not eff_league_id or eff_league_id not in managed_ids:
                return HttpResponseForbidden("You can only revoke roles within leagues you administer.")

        assignment.is_active = False
        assignment.save(update_fields=['is_active'])
        messages.success(request, f"Revoked {assignment.get_role_display()} from {assignment.user.display_name}.")
        return redirect('manage_roles')


class MovePlayerTeamView(CommissionerRequiredMixin, View):
    """Moves or adds a player between active-season teams with org/league delegation guards."""

    def post(self, request):
        target_user = get_object_or_404(CustomUser, id=request.POST.get('user_id'))
        to_team = get_object_or_404(
            Team.objects.select_related('season__league', 'church'),
            id=request.POST.get('to_team_id'),
        )
        from_team_id = request.POST.get('from_team_id') or None
        from_team = (
            Team.objects.select_related('season__league', 'church').filter(id=from_team_id).first()
            if from_team_id else None
        )
        allow_cross_org = request.POST.get('allow_cross_org') in ('on', 'true', '1')

        is_overall = request.user.is_overall_commissioner
        is_league_commish = _is_league_or_overall_commish(request.user)

        if not is_league_commish:
            managed_church_ids = set(_managed_churches_for_user(request.user).values_list('id', flat=True))
            if target_user.id != request.user.id and target_user.church_id not in managed_church_ids:
                return HttpResponseForbidden("You can only move members belonging to your own organization.")
            if to_team.church_id not in managed_church_ids:
                return HttpResponseForbidden("Destination team must belong to your own organization.")
            if from_team and from_team.church_id not in managed_church_ids:
                return HttpResponseForbidden("Source team must belong to your own organization.")
        elif not is_overall:
            managed_ids = set(_managed_leagues_for_user(request.user).values_list('id', flat=True))
            if to_team.league_id not in managed_ids:
                return HttpResponseForbidden("Destination team must belong to a league you administer.")
            if target_user.church_id and to_team.church_id != target_user.church_id and not allow_cross_org:
                return HttpResponseForbidden("Destination team belongs to a different organization than the player. Check 'Allow cross-organization move' to override.")
        else:
            if target_user.church_id and to_team.church_id != target_user.church_id and not allow_cross_org:
                return HttpResponseForbidden("Destination team belongs to a different organization than the player. Check 'Allow cross-organization move' to override.")

        if from_team and from_team.id != to_team.id:
            from_team.players.remove(target_user)
            SeasonRegistration.objects.filter(
                season=from_team.season,
                player=target_user,
                preferred_team=from_team,
            ).update(preferred_team=to_team if from_team.season_id == to_team.season_id else None)

        to_team.players.add(target_user)
        SeasonRegistration.objects.update_or_create(
            season=to_team.season,
            player=target_user,
            defaults={
                'preferred_team': to_team,
                'status': 'approved',
                'waiver_agreed': target_user.waiver_signed,
            },
        )

        if from_team and from_team.id != to_team.id:
            messages.success(request, f"Moved {target_user.display_name} from {from_team.name} to {to_team.name}.")
        else:
            messages.success(request, f"Added {target_user.display_name} to {to_team.name}.")
        return redirect('manage_roles')
