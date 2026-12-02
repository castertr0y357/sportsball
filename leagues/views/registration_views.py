"""
Views for Player Season Registration, Free Agent placement, and Roster Importing.
"""

from __future__ import annotations
from typing import Any
from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.generic import View
from leagues.models import Season, SeasonRegistration, Team
from leagues.forms import SeasonRegistrationForm
from leagues.views.mixins import SeasonAdminRequiredMixin


class RegisterForSeasonView(LoginRequiredMixin, View):
    """Submits player registration (preferred team or free agent) and executes digital liability waiver."""

    def get(self, request, season_id: int):
        season = get_object_or_404(Season.objects.select_related('league'), id=season_id)
        gender_eligible, gender_block_reason = season.league.check_gender_eligibility(request.user)
        existing = SeasonRegistration.objects.filter(season=season, player=request.user).first()
        form = SeasonRegistrationForm(
            instance=existing,
            season=season,
            initial={'waiver_agreed': request.user.waiver_signed}
        )
        return render(request, 'leagues/season_register.html', {
            'form': form,
            'season': season,
            'gender_eligible': gender_eligible,
            'gender_block_reason': gender_block_reason,
        })

    def post(self, request, season_id: int):
        season = get_object_or_404(Season.objects.select_related('league'), id=season_id)
        next_url = request.POST.get('next', '')
        gender_eligible, gender_block_reason = season.league.check_gender_eligibility(request.user)
        if not gender_eligible:
            if gender_block_reason == 'missing_gender':
                messages.error(request, "Please set your gender on your Profile before registering for a Men's or Women's league.")
                return redirect('edit_profile')
            messages.error(request, gender_block_reason)
            if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}):
                return redirect(next_url)
            return redirect('season_list', league_id=season.league_id)

        existing = SeasonRegistration.objects.filter(season=season, player=request.user).first()
        form = SeasonRegistrationForm(request.POST, instance=existing, season=season)
        if form.is_valid():
            reg = form.save(commit=False)
            reg.season = season
            reg.player = request.user
            reg.is_free_agent = reg.preferred_team_id is None
            positions = form.cleaned_data.get('preferred_positions_choices') or []
            reg.preferred_positions = ', '.join(positions)
            request.user.is_free_agent = reg.is_free_agent
            request.user.save(update_fields=['is_free_agent'])
            if reg.waiver_agreed and not request.user.waiver_signed:
                request.user.sign_waiver(request.user.display_name)
            reg.save()
            messages.success(request, f"Registration submitted for {season.name}!")
            if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}):
                return redirect(next_url)
            return redirect('season_detail', season_id=season.id)

        return render(request, 'leagues/season_register.html', {
            'form': form,
            'season': season,
            'gender_eligible': gender_eligible,
            'gender_block_reason': gender_block_reason,
        })


class AssignRegistrationView(LoginRequiredMixin, View):
    """Assigns free agents or preferred registrations to a team roster and updates dues."""

    def post(self, request, reg_id: int):
        reg = get_object_or_404(
            SeasonRegistration.objects.select_related('season__league', 'player__church', 'preferred_team__church'),
            id=reg_id
        )
        user = request.user
        if not user.can_manage_teams:
            messages.error(request, "You do not have permission to manage registrations.")
            return redirect('season_detail', season_id=reg.season_id)

        team_id = request.POST.get('team_id')
        action = request.POST.get('action', 'approve')

        if action == 'toggle_dues':
            can_manage_dues = (
                user.is_overall_commissioner or
                user.can_manage_league(reg.season.league) or
                (reg.player.church and user.can_manage_church(reg.player.church))
            )
            if not can_manage_dues:
                messages.error(request, "Only Church or League Commissioners can update player dues status.")
                return redirect('season_detail', season_id=reg.season_id)

            reg.dues_paid = not reg.dues_paid
            reg.save(update_fields=['dues_paid'])
            for t in reg.season.teams.filter(players=reg.player):
                t.sync_dues_status()
            messages.success(request, f"Updated dues status for {reg.player.display_name}.")

        elif action == 'approve':
            target_team = get_object_or_404(Team, id=team_id, season=reg.season) if team_id else reg.preferred_team
            if not target_team:
                messages.error(request, "Please select a team to assign this player to.")
                return redirect('season_detail', season_id=reg.season_id)

            can_assign_to_target = (
                user.is_overall_commissioner or
                user.can_manage_league(reg.season.league) or
                user.can_manage_church(target_team.church) or
                target_team.captain_id == user.id
            )
            if not can_assign_to_target:
                messages.error(request, f"You do not have permission to roster players to {target_team.name}.")
                return redirect('season_detail', season_id=reg.season_id)

            already_on_target = target_team.players.filter(id=reg.player_id).exists()
            if not already_on_target and target_team.players.count() >= reg.season.max_roster_size:
                messages.error(
                    request,
                    f"{target_team.name} is already full ({reg.season.max_roster_size}/{reg.season.max_roster_size})."
                )
                return redirect('season_detail', season_id=reg.season_id)

            for old_team in reg.season.teams.filter(players=reg.player).exclude(id=target_team.id):
                old_team.players.remove(reg.player)
                old_team.sync_dues_status()

            target_team.players.add(reg.player)
            reg.preferred_team = target_team
            reg.status = 'approved'
            reg.is_free_agent = False
            reg.save()
            target_team.sync_dues_status()
            reg.player.is_free_agent = False
            reg.player.save(update_fields=['is_free_agent'])
            messages.success(request, f"{reg.player.display_name} assigned to {target_team.name}!")

        return redirect('season_detail', season_id=reg.season_id)


class ImportSeasonTeamsView(SeasonAdminRequiredMixin, View):
    """Allows League Commissioner to 1-tap re-use / import teams from an earlier season."""

    def get(self, request, season_id: int):
        season = self.get_season()
        league = season.league
        other_seasons = league.seasons.exclude(id=season.id).order_by('-start_date')
        selected_source_id = request.GET.get('source_season_id')
        source_season = None
        source_teams = []

        if selected_source_id:
            source_season = get_object_or_404(Season, id=selected_source_id, league=league)
            source_teams = source_season.teams.all().select_related('church', 'captain')

        return render(request, 'leagues/import_teams.html', {
            'season': season,
            'league': league,
            'other_seasons': other_seasons,
            'source_season': source_season,
            'source_teams': source_teams,
        })

    def post(self, request, season_id: int):
        season = self.get_season()
        league = season.league
        selected_source_id = request.POST.get('source_season_id')
        source_season = get_object_or_404(Season, id=selected_source_id, league=league)

        team_ids = request.POST.getlist('selected_teams')
        if not team_ids:
            messages.warning(request, "No teams selected for import.")
            return redirect(f"{request.path}?source_season_id={selected_source_id}")

        existing_names = set(season.teams.values_list('name', flat=True))
        imported_count = 0
        for st in source_season.teams.filter(id__in=team_ids):
            if st.name not in existing_names:
                Team.objects.create(
                    name=st.name,
                    league=league,
                    season=season,
                    church=st.church,
                    captain=st.captain,
                    team_color=st.team_color,
                    dues_paid=False,
                    default_lineup=st.default_lineup,
                )
                existing_names.add(st.name)
                imported_count += 1

        messages.success(request, f"Successfully imported {imported_count} team(s) into {season.name}.")
        return redirect('season_detail', season_id=season_id)


class AddExistingTeamsToSeasonView(SeasonAdminRequiredMixin, View):
    """Adds existing teams from other seasons (and optionally their rosters) into the target season."""

    def post(self, request, season_id: int):
        season = self.get_season()
        league = season.league
        team_ids = request.POST.getlist('team_ids')
        copy_rosters = request.POST.get('copy_rosters') in ('on', 'true', '1')
        next_url = request.POST.get('next', '')

        if not team_ids:
            messages.warning(request, "Please select at least one team to add.")
        else:
            existing_names = set(season.teams.values_list('name', flat=True))
            added_count = 0
            source_teams = Team.objects.filter(id__in=team_ids).select_related('church', 'captain', 'intro_track').prefetch_related('players')
            for src in source_teams:
                if src.name in existing_names:
                    continue
                new_team = Team.objects.create(
                    name=src.name,
                    league=league,
                    season=season,
                    church=src.church,
                    captain=src.captain,
                    team_color=src.team_color,
                    intro_track=src.intro_track,
                    dues_paid=False,
                    default_lineup=src.default_lineup,
                )
                if copy_rosters:
                    players = list(src.players.all())
                    if players:
                        new_team.players.add(*players)
                        for p in players:
                            SeasonRegistration.objects.get_or_create(
                                season=season,
                                player=p,
                                defaults={
                                    'preferred_team': new_team,
                                    'is_free_agent': False,
                                    'status': 'approved',
                                    'waiver_agreed': p.waiver_signed,
                                },
                            )
                elif new_team.captain_id:
                    new_team.players.add(new_team.captain)
                existing_names.add(src.name)
                added_count += 1

            messages.success(request, f"Added {added_count} existing team(s) to {season.name}.")

        if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}):
            return redirect(next_url)
        return redirect('season_detail', season_id=season.id)
