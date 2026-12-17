"""
Views for Team management, roster edits, invites, dues clearance, and team calendar.
"""

from __future__ import annotations
from typing import Any
from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.db.models import Q
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.generic import ListView, DetailView, View
from leagues.models import League, Team, Season, Game, SeasonRegistration, GameLineupEntry
from leagues.forms import TeamForm
from leagues.views.mixins import TeamCoachRequiredMixin, JsonResponseMixin
from leagues.services.calendar_feed import generate_ics_feed
from users.models import CustomUser, UserRoleAssignment


def _sync_team_captain_roles(team: Team, old_captain_id: int | None, assigned_by=None) -> None:
    """Keep scoped Head Coach / Captain role assignments aligned with Team.captain."""
    if old_captain_id and old_captain_id != team.captain_id:
        UserRoleAssignment.objects.filter(
            user_id=old_captain_id,
            role='coach',
            team=team,
            is_active=True,
        ).update(is_active=False)

    if team.captain_id:
        exists = UserRoleAssignment.objects.filter(
            user_id=team.captain_id,
            role='coach',
            team=team,
            is_active=True,
        ).exists()
        if not exists:
            UserRoleAssignment.objects.create(
                user=team.captain,
                role='coach',
                league=team.league,
                season=team.season,
                team=team,
                church=team.church,
                granted_by=assigned_by,
                is_active=True,
            )
        if team.captain.role == 'player':
            team.captain.role = 'coach'
            team.captain.save(update_fields=['role'])


class GlobalTeamListView(ListView):
    """Global directory of all teams across sports, leagues, seasons, and organizations."""
    model = Team
    template_name = 'leagues/global_team_list.html'
    context_object_name = 'teams'

    def get_queryset(self):
        return (
            Team.objects
            .filter(league__is_practice=False)
            .select_related('league', 'season', 'season__league', 'church', 'church__commissioner', 'captain')
            .prefetch_related('players')
            .order_by('season__league__sport', 'season__name', 'name')
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        teams_list = list(context['teams'])
        seen_sports = {}
        seen_churches = {}
        seen_seasons = {}
        has_community_teams = False

        for team in teams_list:
            lg = team.season.league
            if lg.sport not in seen_sports:
                seen_sports[lg.sport] = lg.get_sport_display()
            if team.church_id:
                if team.church_id not in seen_churches:
                    seen_churches[team.church_id] = team.church
            else:
                has_community_teams = True
            if team.season_id not in seen_seasons:
                seen_seasons[team.season_id] = team.season

        context['sports'] = sorted(seen_sports.items(), key=lambda item: item[1])
        context['churches'] = sorted(seen_churches.values(), key=lambda c: c.name.lower())
        context['has_community_teams'] = has_community_teams
        context['seasons'] = sorted(
            seen_seasons.values(),
            key=lambda s: (not s.current, -(s.start_date.toordinal() if s.start_date else 0), s.name.lower()),
        )
        user = self.request.user
        context['show_actions_col'] = bool(
            user.is_authenticated and (
                user.is_league_admin
                or user.is_church_commissioner
                or getattr(user, 'role', '') == 'coach'
                or user.captained_teams.exists()
            )
        )
        return context


class TeamListView(ListView):
    """Lists teams registered in a season along with current standings."""
    model = Team
    template_name = 'leagues/team_list.html'
    context_object_name = 'teams'

    def get_queryset(self):
        self.season = get_object_or_404(Season.objects.select_related('league'), id=self.kwargs['season_id'])
        return Team.objects.filter(season=self.season).select_related('church', 'captain').prefetch_related('players')

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['season'] = self.season
        context['standings'] = self.season.get_standings()
        return context


class TeamCreateView(LoginRequiredMixin, View):
    """Allows church commissioners or league admins to register a team into a season."""

    def dispatch(self, request, *args, **kwargs):
        user = request.user
        if not (user.is_league_admin or user.is_church_commissioner or user.role in ('coach', 'church_admin')):
            messages.error(request, "Only Church Commissioners or League Administrators can register teams in a season.")
            season_id = kwargs.get('season_id')
            return redirect('season_detail', season_id=season_id)
        return super().dispatch(request, *args, **kwargs)

    def get(self, request, season_id: int):
        from core.models import Church
        season = get_object_or_404(Season.objects.select_related('league'), id=season_id)
        user = request.user
        target_church = self._resolve_target_church(request, user)
        form = TeamForm(user=user, target_church=target_church, initial={
            'church': target_church,
            'captain': user if user.role == 'coach' else None,
        })
        return render(request, 'leagues/create_team.html', {
            'form': form,
            'season': season,
            'target_church': target_church,
        })

    def post(self, request, season_id: int):
        season = get_object_or_404(Season.objects.select_related('league'), id=season_id)
        user = request.user
        target_church = self._resolve_target_church(request, user)
        form = TeamForm(request.POST, user=user, target_church=target_church)
        if form.is_valid():
            team = form.save(commit=False)
            team.season = season
            team.league = season.league
            team.save()

            if team.captain:
                team.players.add(team.captain)
                SeasonRegistration.objects.update_or_create(
                    season=season,
                    player=team.captain,
                    defaults={
                        'preferred_team': team,
                        'status': 'approved',
                        'waiver_agreed': team.captain.waiver_signed,
                    }
                )
            _sync_team_captain_roles(team, old_captain_id=None, assigned_by=user)
            messages.success(request, f"Team '{team.name}' registered successfully! The Team Captain can now invite players.")
            return redirect('team_detail', team_id=team.id)

        return render(request, 'leagues/create_team.html', {
            'form': form,
            'season': season,
            'target_church': target_church,
        })

    def _resolve_target_church(self, request, user):
        from core.models import Church
        church_id = request.GET.get('church_id')
        if church_id:
            target = Church.objects.filter(id=church_id).first()
            if target:
                return target
        return user.managed_churches.first() or user.church


class TeamUpdateView(LoginRequiredMixin, View):
    """Allows team captains and commissioners to edit team details."""

    def _get_team_and_check_perm(self, request, team_id: int):
        team = get_object_or_404(
            Team.objects.select_related('league', 'season', 'church', 'captain'),
            id=team_id,
        )
        user = request.user
        is_commish = (
            user.is_league_admin
            or user.is_overall_commissioner
            or user.can_manage_league(team.league)
            or (team.church and user.can_manage_church(team.church))
        )
        is_captain = team.captain_id == user.id
        return team, is_commish, is_captain

    def _build_form(self, request, team: Team, is_commish: bool, data=None):
        form = TeamForm(data, instance=team, user=request.user, target_church=team.church)
        if not is_commish:
            form.fields.pop('church', None)
            form.fields.pop('captain', None)
        return form

    def get(self, request, team_id: int):
        team, is_commish, is_captain = self._get_team_and_check_perm(request, team_id)
        if not (is_commish or is_captain):
            messages.error(request, "Only team captains or commissioners can edit this team.")
            return redirect('team_detail', team_id=team.id)

        form = self._build_form(request, team, is_commish)
        next_url = request.GET.get('next', '')
        return render(request, 'leagues/edit_team.html', {
            'form': form,
            'team': team,
            'next_url': next_url,
        })

    def post(self, request, team_id: int):
        team, is_commish, is_captain = self._get_team_and_check_perm(request, team_id)
        if not (is_commish or is_captain):
            messages.error(request, "Only team captains or commissioners can edit this team.")
            return redirect('team_detail', team_id=team.id)

        old_captain_id = team.captain_id
        form = self._build_form(request, team, is_commish, data=request.POST)
        next_url = request.POST.get('next', '')
        if form.is_valid():
            team = form.save()
            if team.captain_id:
                team.players.add(team.captain)
            _sync_team_captain_roles(team, old_captain_id=old_captain_id, assigned_by=request.user)
            messages.success(request, f"Updated team '{team.name}'.")
            if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}):
                return redirect(next_url)
            return redirect('team_detail', team_id=team.id)

        return render(request, 'leagues/edit_team.html', {
            'form': form,
            'team': team,
            'next_url': next_url,
        })


class TeamDetailView(DetailView):
    """Team roster dashboard, schedule, pending requests, and church member quick-add."""
    model = Team
    pk_url_kwarg = 'team_id'
    template_name = 'leagues/team_detail.html'
    context_object_name = 'team'

    def get_queryset(self):
        return Team.objects.select_related('league', 'season', 'church', 'captain').prefetch_related('players')

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        team = self.object
        games = (
            Game.objects.filter(season=team.season).filter(team1=team) |
            Game.objects.filter(season=team.season).filter(team2=team)
        ).select_related('team1', 'team2').order_by('date')
        pending_requests = team.registration_requests.filter(status='pending').select_related('player')
        is_captain_or_admin = (
            self.request.user.is_authenticated and self.request.user.can_manage_team(team)
        )
        invite_url = team.get_invite_url(self.request)

        available_church_members = []
        if is_captain_or_admin and team.church:
            rostered_in_season_ids = [
                pid for pid in Team.objects.filter(season=team.season).values_list('players__id', flat=True)
                if pid is not None
            ]
            available_church_members = list(
                team.church.members.exclude(id__in=rostered_in_season_ids).order_by('first_name', 'last_name')
            )

        context.update({
            'games': games,
            'pending_requests': pending_requests,
            'is_captain_or_admin': is_captain_or_admin,
            'invite_url': invite_url,
            'available_church_members': available_church_members,
        })
        return context


class ManageRosterPlayerView(TeamCoachRequiredMixin, View):
    """Updates roster positions, jersey numbers, captain designations, or quick-adds church members."""

    def post(self, request, team_id: int):
        team = self.get_team()
        action = request.POST.get('action')

        if action == 'update_player':
            player_id = request.POST.get('player_id')
            player = get_object_or_404(CustomUser, id=player_id)
            if not team.players.filter(id=player.id).exists():
                messages.error(request, f"{player.display_name} is not on this team's roster.")
                return redirect('team_detail', team_id=team.id)

            jersey_val = request.POST.get('jersey_number', '').strip()
            pos_val = request.POST.get('preferred_position', '').strip()
            gender_val = request.POST.get('gender', '').strip()

            if jersey_val and jersey_val.isdigit():
                player.jersey_number = int(jersey_val)
            elif jersey_val == '':
                player.jersey_number = None

            if pos_val:
                player.preferred_position = pos_val

            if gender_val in ('M', 'F', 'O', ''):
                player.gender = gender_val

            player.save(update_fields=['jersey_number', 'preferred_position', 'gender'])

            if request.headers.get('x-requested-with') == 'XMLHttpRequest':
                return JsonResponse({
                    'status': 'ok',
                    'player_id': player.id,
                    'jersey_number': player.jersey_number,
                    'preferred_position': player.preferred_position,
                    'gender': player.gender,
                })
            messages.success(request, f"Updated roster profile for {player.display_name}.")

        elif action == 'bulk_update_jerseys':
            updated_count = 0
            for player in team.players.all():
                raw_val = (request.POST.get(f'jersey_{player.id}') or '').strip()
                if raw_val == '':
                    new_jersey = None
                elif raw_val.isdigit():
                    new_jersey = int(raw_val)
                else:
                    continue
                if player.jersey_number != new_jersey:
                    player.jersey_number = new_jersey
                    player.save(update_fields=['jersey_number'])
                    updated_count += 1
            messages.success(request, "Roster jersey numbers saved.")

        elif action == 'remove_player':
            player_id = request.POST.get('player_id')
            player = get_object_or_404(CustomUser, id=player_id)
            if player.id == team.captain_id:
                messages.error(request, "Cannot drop the team captain. Assign a different captain first.")
            else:
                team.players.remove(player)
                team.sync_dues_status()
                GameLineupEntry.objects.filter(team=team, player=player, game__status='scheduled').delete()
                messages.success(request, f"Removed {player.display_name} from the {team.name} roster.")

        elif action == 'set_captain':
            player_id = request.POST.get('player_id')
            player = get_object_or_404(CustomUser, id=player_id)
            if team.players.filter(id=player.id).exists():
                team.captain = player
                team.save(update_fields=['captain'])
                messages.success(request, f"Assigned {player.display_name} as Team Captain for {team.name}!")
            else:
                messages.error(request, "New captain must be on the team roster.")

        elif action == 'quick_add_player':
            if team.players.count() >= team.season.max_roster_size:
                messages.error(request, f"Cannot add player: '{team.name}' has reached the roster cap ({team.season.max_roster_size}).")
            else:
                player_id = request.POST.get('player_id')
                player = get_object_or_404(CustomUser, id=player_id)
                if (team.church and player.church_id == team.church_id) or player.is_free_agent or request.user.can_manage_league(team.league):
                    team.players.add(player)
                    SeasonRegistration.objects.update_or_create(
                        season=team.season,
                        player=player,
                        defaults={
                            'preferred_team': team,
                            'status': 'approved',
                            'waiver_agreed': player.waiver_signed,
                        }
                    )
                    team.sync_dues_status()
                    messages.success(request, f"⚡ Added {player.display_name} to {team.name} roster!")
                else:
                    messages.error(request, f"{player.display_name} is not a member of {team.church.name if team.church else 'this church'}.")

        return redirect('team_detail', team_id=team.id)


class JoinTeamView(LoginRequiredMixin, View):
    """Direct join attempt informational redirect."""

    def get(self, request, team_id: int):
        team = get_object_or_404(Team.objects.select_related('season'), id=team_id)
        messages.info(request, "Joining a team roster requires an invite link from the Team Captain or an assignment by your Church Commissioner.")
        return redirect('team_detail', team_id=team.id)


class JoinTeamByInviteView(View):
    """Onboarding view for players clicking a secret team invite link."""

    def get(self, request, invite_code: str):
        team = get_object_or_404(
            Team.objects.select_related('league', 'season', 'church', 'captain').prefetch_related('players'),
            invite_code=invite_code
        )
        if not request.user.is_authenticated:
            return redirect(f"{reverse('register')}?invite={invite_code}")

        ok, reason = team.league.check_gender_eligibility(request.user)
        if not ok:
            if reason == 'missing_gender':
                messages.error(request, "Please set your gender on your Profile before joining a Men's or Women's league team.")
                return redirect('edit_profile')
            messages.error(request, reason)
            return redirect('team_detail', team_id=team.id)

        if request.user in team.players.all():
            messages.info(request, f"You are already on the roster for {team.name}!")
            return redirect('team_detail', team_id=team.id)

        return render(request, 'leagues/join_team_confirm.html', {'team': team})

    def post(self, request, invite_code: str):
        team = get_object_or_404(
            Team.objects.select_related('league', 'season', 'church', 'captain').prefetch_related('players'),
            invite_code=invite_code
        )
        if not request.user.is_authenticated:
            return redirect(f"{reverse('register')}?invite={invite_code}")

        ok, reason = team.league.check_gender_eligibility(request.user)
        if not ok:
            if reason == 'missing_gender':
                messages.error(request, "Please set your gender on your Profile before joining a Men's or Women's league team.")
                return redirect('edit_profile')
            messages.error(request, reason)
            return redirect('team_detail', team_id=team.id)

        if request.user in team.players.all():
            messages.info(request, f"You are already on the roster for {team.name}!")
            return redirect('team_detail', team_id=team.id)

        if team.players.count() >= team.season.max_roster_size:
            messages.error(request, f"'{team.name}' has reached the maximum roster size ({team.season.max_roster_size}).")
            return redirect('team_detail', team_id=team.id)

        team.players.add(request.user)
        request.user.is_free_agent = False
        request.user.save(update_fields=['is_free_agent'])
        SeasonRegistration.objects.update_or_create(
            season=team.season,
            player=request.user,
            defaults={
                'preferred_team': team,
                'is_free_agent': False,
                'status': 'approved',
                'waiver_agreed': request.user.waiver_signed,
            }
        )
        messages.success(request, f"You have joined {team.name}!")
        return redirect('team_detail', team_id=team.id)


class ToggleTeamDuesView(LoginRequiredMixin, View):
    """1-Tap Season Dues clearance toggle for League Commissioners."""

    def post(self, request, team_id: int):
        return self._toggle_dues(request, team_id)

    def get(self, request, team_id: int):
        return self._toggle_dues(request, team_id)

    def _toggle_dues(self, request, team_id: int):
        team = get_object_or_404(Team.objects.select_related('league', 'season'), id=team_id)
        if not request.user.can_manage_league(team.league):
            messages.error(request, "Only League Commissioners can update team fee dues.")
            return redirect('season_detail', season_id=team.season_id)

        team.dues_paid = not team.dues_paid
        team.save(update_fields=['dues_paid'])

        for player in team.players.all():
            reg = SeasonRegistration.objects.filter(season=team.season, player=player).first()
            if reg:
                if reg.dues_paid != team.dues_paid:
                    reg.dues_paid = team.dues_paid
                    reg.save(update_fields=['dues_paid'])
            else:
                SeasonRegistration.objects.create(
                    season=team.season,
                    player=player,
                    preferred_team=team,
                    status='approved',
                    is_free_agent=False,
                    waiver_agreed=player.waiver_signed,
                    dues_paid=team.dues_paid,
                )

        if request.headers.get('x-requested-with') == 'XMLHttpRequest':
            return JsonResponse({'status': 'ok', 'dues_paid': team.dues_paid, 'team_name': team.name})

        status_str = f"Paid (${team.season.registration_fee})" if team.dues_paid else "Unpaid"
        messages.success(request, f"Updated dues for '{team.name}': {status_str}")
        return redirect('season_detail', season_id=team.season_id)


class TeamCalendarIcsView(View):
    """Subscribable iCalendar feed (.ics) for a specific team's match schedule."""

    def get(self, request, team_id: int):
        team = get_object_or_404(Team.objects.select_related('season', 'season__league'), id=team_id)
        games = Game.objects.filter(
            Q(team1=team) | Q(team2=team)
        ).select_related('team1', 'team2', 'season', 'season__league').order_by('date')

        cal_name = f"{team.name} ({team.season.name if team.season else 'SportsBall'})"
        ics_body = generate_ics_feed(games, calendar_name=cal_name, request=request)
        filename = f"{team.name.replace(' ', '_')}_schedule.ics"

        response = HttpResponse(ics_body, content_type='text/calendar; charset=utf-8')
        response['Content-Disposition'] = f'attachment; filename="{filename}"'
        return response


class TeamSafetyRosterView(LoginRequiredMixin, View):
    """
    Printable 1-click Safety & Emergency Contact Roster for coaches, referees, and commissioners.
    Displays emergency contact names, emergency contact phones, and waiver status.
    """

    def get(self, request, team_id: int):
        team = get_object_or_404(
            Team.objects.select_related('league', 'season', 'church', 'captain'),
            id=team_id
        )
        is_captain = team.captain_id == request.user.id
        is_commish = (
            request.user.is_overall_commissioner
            or request.user.can_manage_league(team.league)
            or (team.church and request.user.can_manage_church(team.church))
        )
        is_official = getattr(request.user, 'role', '') == 'referee' or request.user.is_staff

        if not (is_captain or is_commish or is_official):
            messages.error(request, "Permission denied: Only team captains, league commissioners, or officials may access emergency rosters.")
            return redirect('team_detail', team_id=team.id)

        players = list(team.players.all().order_by('jersey_number', 'last_name', 'first_name'))

        return render(request, 'leagues/team_safety_roster.html', {
            'team': team,
            'players': players,
            'printed_at': timezone.now(),
        })


team_safety_roster = TeamSafetyRosterView.as_view()
