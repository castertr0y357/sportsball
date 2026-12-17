"""
Views for League management, master venue pools, and master officials pools.
"""

from __future__ import annotations
from typing import Any
from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse_lazy
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.generic import ListView, CreateView, View
from leagues.models import League, LeagueVenue, Season
from leagues.forms import LeagueForm
from leagues.views.mixins import LeagueAdminRequiredMixin
from users.models import CustomUser, UserRoleAssignment


def _sync_league_commissioner_roles(league: League, old_admin_id: int | None, assigned_by=None) -> None:
    """Keep scoped League Commissioner assignments aligned with League.admin."""
    if old_admin_id and old_admin_id != league.admin_id:
        UserRoleAssignment.objects.filter(
            user_id=old_admin_id,
            role='league_admin',
            league=league,
            is_active=True,
        ).update(is_active=False)

    if league.admin_id:
        exists = UserRoleAssignment.objects.filter(
            user_id=league.admin_id,
            role='league_admin',
            league=league,
            is_active=True,
        ).exists()
        if not exists:
            UserRoleAssignment.objects.create(
                user=league.admin,
                role='league_admin',
                league=league,
                granted_by=assigned_by,
                is_active=True,
            )
        if league.admin.role in ('player', 'coach', 'church_admin', 'referee'):
            league.admin.role = 'league_admin'
            league.admin.save(update_fields=['role'])


class LeagueListView(ListView):
    """Public list of active sports leagues with associated seasons."""
    model = League
    template_name = 'leagues/league_list.html'
    context_object_name = 'leagues'

    def get_queryset(self):
        qs = League.objects.filter(is_practice=False).select_related('admin').prefetch_related('seasons').order_by('-is_active', 'name')
        user = self.request.user
        if not (user.is_authenticated and (user.is_league_admin or user.is_overall_commissioner)):
            qs = qs.filter(is_active=True)
        return qs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        user = self.request.user
        if user.is_authenticated and (user.is_league_admin or user.is_overall_commissioner):
            context['create_league_form'] = LeagueForm(initial={'admin': user})
        return context


class LeagueCreateView(LoginRequiredMixin, CreateView):
    """Allows league commissioners to configure and establish a new league."""
    model = League
    form_class = LeagueForm
    template_name = 'leagues/create_league.html'
    success_url = reverse_lazy('league_list')

    def dispatch(self, request, *args, **kwargs):
        if not (request.user.is_overall_commissioner or request.user.is_league_admin):
            messages.error(request, "You don't have permission to create leagues.")
            return redirect('league_list')
        return super().dispatch(request, *args, **kwargs)

    def get_initial(self):
        initial = super().get_initial()
        initial['admin'] = self.request.user
        return initial

    def form_valid(self, form):
        league = form.save()
        _sync_league_commissioner_roles(league, old_admin_id=None, assigned_by=self.request.user)
        messages.success(self.request, f"League '{league.name}' created successfully.")
        return redirect('league_list')


class LeagueUpdateView(LeagueAdminRequiredMixin, View):
    """Allows commissioners to edit an existing league's details, division, and commissioner."""

    def get(self, request, league_id: int):
        league = self.get_league()
        form = LeagueForm(instance=league)
        next_url = request.GET.get('next', '')
        return render(request, 'leagues/edit_league.html', {
            'form': form,
            'league': league,
            'next_url': next_url,
        })

    def post(self, request, league_id: int):
        league = self.get_league()
        old_admin_id = league.admin_id
        form = LeagueForm(request.POST, instance=league)
        next_url = request.POST.get('next', '')
        if form.is_valid():
            league = form.save()
            _sync_league_commissioner_roles(league, old_admin_id=old_admin_id, assigned_by=request.user)
            messages.success(request, f"Updated league '{league.name}'.")
            if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}):
                return redirect(next_url)
            return redirect('season_list', league_id=league.id)

        return render(request, 'leagues/edit_league.html', {
            'form': form,
            'league': league,
            'next_url': next_url,
        })


class ToggleLeagueActiveView(LeagueAdminRequiredMixin, View):
    """Toggles active/inactive status of a league."""

    def post(self, request, league_id: int):
        league = self.get_league()
        league.is_active = not league.is_active
        league.save(update_fields=['is_active'])
        state = "active" if league.is_active else "inactive"
        messages.success(request, f"Marked '{league.name}' as {state}.")
        next_url = request.POST.get('next', '')
        if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}):
            return redirect(next_url)
        return redirect('league_list')


class DeleteLeagueView(LeagueAdminRequiredMixin, View):
    """Decommissions and deletes a league."""

    def post(self, request, league_id: int):
        league = self.get_league()
        name = league.name
        league.delete()
        messages.info(request, f"Deleted league '{name}'.")
        return redirect('league_list')


class LeaguePoolsView(LeagueAdminRequiredMixin, View):
    """Commissioner dashboard for managing master officials and venues across all seasons."""

    def get(self, request, league_id: int):
        from core.models import Church
        league = self.get_league()
        seasons = league.seasons.all()
        venues = league.venues.select_related('organization').all().order_by('name')
        officials = league.master_officials_pool.all().order_by('first_name', 'last_name')
        available_users = CustomUser.objects.filter(is_active=True).exclude(
            id__in=officials.values_list('id', flat=True)
        ).order_by('first_name', 'last_name')[:40]

        return render(request, 'leagues/manage_pools.html', {
            'league': league,
            'seasons': seasons,
            'venues': venues,
            'churches': Church.objects.filter(is_active=True).order_by('name'),
            'officials': officials,
            'available_users': available_users,
            'available_officials': available_users,
        })


class AddLeagueVenueView(LeagueAdminRequiredMixin, View):
    """Adds a new home court or field to the league master venue pool."""

    def post(self, request, league_id: int):
        from core.models import Church
        league = self.get_league()
        name = request.POST.get('name', '').strip()
        address = request.POST.get('address', '').strip()
        notes = request.POST.get('notes', '').strip()
        org_id = request.POST.get('organization_id') or None
        org = Church.objects.filter(id=org_id).first() if org_id else None
        contact_name = request.POST.get('contact_name', '').strip()
        contact_phone = request.POST.get('contact_phone', '').strip()
        contact_email = request.POST.get('contact_email', '').strip()
        if name:
            LeagueVenue.objects.create(
                league=league,
                organization=org,
                name=name,
                address=address,
                contact_name=contact_name,
                contact_phone=contact_phone,
                contact_email=contact_email,
                notes=notes,
                is_active=True
            )
            messages.success(request, f"✓ Added venue '{name}' to league resources.")
        else:
            messages.error(request, "Venue name cannot be blank.")
        return redirect('manage_league_pools', league_id=league.id)


class EditLeagueVenueView(LeagueAdminRequiredMixin, View):
    """Updates an existing venue/field's details, organization, contact info, and notes."""

    def post(self, request, league_id: int, venue_id: int):
        from core.models import Church
        league = self.get_league()
        venue = get_object_or_404(LeagueVenue, id=venue_id, league=league)
        name = request.POST.get('name', '').strip()
        if not name:
            messages.error(request, "Venue name cannot be blank.")
            return redirect('manage_league_pools', league_id=league.id)
        org_id = request.POST.get('organization_id') or None
        venue.name = name
        venue.address = request.POST.get('address', '').strip()
        venue.organization = Church.objects.filter(id=org_id).first() if org_id else None
        venue.contact_name = request.POST.get('contact_name', '').strip()
        venue.contact_phone = request.POST.get('contact_phone', '').strip()
        venue.contact_email = request.POST.get('contact_email', '').strip()
        venue.notes = request.POST.get('notes', '').strip()
        venue.save(update_fields=[
            'name', 'address', 'organization', 'contact_name', 'contact_phone', 'contact_email', 'notes'
        ])
        messages.success(request, f"Updated venue '{venue.name}'.")
        return redirect('manage_league_pools', league_id=league.id)


class ToggleLeagueVenueView(LeagueAdminRequiredMixin, View):
    """Enables or disables a venue for automatic schedule generation."""

    def post(self, request, league_id: int, venue_id: int):
        league = self.get_league()
        venue = get_object_or_404(LeagueVenue, id=venue_id, league=league)
        venue.is_active = not venue.is_active
        venue.save(update_fields=['is_active'])
        status_str = "active" if venue.is_active else "inactive"
        messages.success(request, f"Venue '{venue.name}' is now marked as {status_str}.")
        return redirect('manage_league_pools', league_id=league.id)


class DeleteLeagueVenueView(LeagueAdminRequiredMixin, View):
    """Removes a venue from the league pool."""

    def post(self, request, league_id: int, venue_id: int):
        league = self.get_league()
        venue = get_object_or_404(LeagueVenue, id=venue_id, league=league)
        v_name = venue.name
        venue.delete()
        messages.info(request, f"Deleted venue '{v_name}' from league pool.")
        return redirect('manage_league_pools', league_id=league.id)


class AddLeagueOfficialView(LeagueAdminRequiredMixin, View):
    """Adds a referee or umpire to the league master pool."""

    def post(self, request, league_id: int):
        league = self.get_league()
        user_id = request.POST.get('user_id')
        user = get_object_or_404(CustomUser, id=user_id)
        league.master_officials_pool.add(user)
        messages.success(request, f"✓ Added {user.display_name} to league master officials pool.")
        return redirect('manage_league_pools', league_id=league.id)


class RemoveLeagueOfficialView(LeagueAdminRequiredMixin, View):
    """Removes an official from the league master pool."""

    def post(self, request, league_id: int, user_id: int):
        league = self.get_league()
        user = get_object_or_404(CustomUser, id=user_id)
        league.master_officials_pool.remove(user)
        messages.info(request, f"Removed {user.display_name} from league master officials pool.")
        return redirect('manage_league_pools', league_id=league.id)
