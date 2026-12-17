"""
Views for Precision Walk-Up Audio Studio, Dual-Slider Trimming,
Team Intro Anthems for All Sports, Official Veto Moderation, and League Jukebox.
"""
from __future__ import annotations
import json
from typing import Any
from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.files.base import ContentFile
from django.db import transaction
from django.db.models import Q
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.text import slugify
from django.views.generic import View
from leagues.models import Team
from users.models import AudioTrack, CustomUser
from users.services.audio_studio_service import is_ffmpeg_available, splice_audio_segments, transcode_to_mp3


class AudioStudioView(LoginRequiredMixin, View):
    """Interactive Walk-Up & Team Intro Audio Studio with 4 tabs."""

    def get(self, request):
        user = request.user
        my_tracks = AudioTrack.objects.filter(user=user).select_related('replacement_track').order_by('-created_at')
        active_walkup = user.active_walkup_track

        # Managed teams for team intro anthems (exclude Practice Sandbox dummy teams)
        managed_teams = Team.objects.filter(
            Q(captain=user) |
            (Q(season__league__admin=user) if hasattr(user, 'is_league_admin') and user.is_league_admin else Q(pk__in=[]))
        ).filter(league__is_practice=False, season__league__is_practice=False).select_related('league', 'season', 'church', 'intro_track').distinct()
        if user.is_overall_commissioner:
            managed_teams = Team.objects.filter(
                league__is_practice=False, season__league__is_practice=False
            ).select_related('league', 'season', 'church', 'intro_track').order_by('name').distinct()[:25]

        # Moderation permissions: Coach, Referee, Church Commissioner, League Admin, Overall Admin
        can_league_veto = (
            user.is_overall_commissioner
            or getattr(user, 'is_league_admin', False)
            or getattr(user, 'is_referee', False)
            or getattr(user, 'is_church_admin', False)
            or user.role in ['church_admin', 'referee', 'league_admin', 'admin']
        )
        can_moderate = can_league_veto or user.role == 'coach' or user.captained_teams.exists()
        coach_player_ids = set(
            CustomUser.objects.filter(teams__captain=user).values_list('id', flat=True)
        )
        managed_team_ids = set(managed_teams.values_list('id', flat=True)) if managed_teams else set()

        # League Jukebox: admins see all approved tracks (including private); players/coaches see public Jukebox
        jukebox_qs = AudioTrack.objects.filter(status='approved')
        if not can_league_veto:
            jukebox_qs = jukebox_qs.filter(is_public_jukebox=True)
        jukebox_tracks = jukebox_qs.select_related('user', 'team').order_by('-created_at')[:100]

        # Veto notifications for the current user
        vetoed_tracks = [t for t in my_tracks if t.is_vetoed]

        all_approved_tracks = AudioTrack.objects.filter(status='approved').order_by('title')[:100]

        return render(request, 'users/audio_studio.html', {
            'my_tracks': my_tracks,
            'active_walkup': active_walkup,
            'managed_teams': managed_teams,
            'jukebox_tracks': jukebox_tracks,
            'vetoed_tracks': vetoed_tracks,
            'can_moderate': can_moderate,
            'can_league_veto': can_league_veto,
            'coach_player_ids': coach_player_ids,
            'managed_team_ids': managed_team_ids,
            'all_approved_tracks': all_approved_tracks,
            'initial_tab': request.GET.get('tab', 'my_clips'),
            'selected_team_id': request.GET.get('team_id', ''),
        })


class AudioUploadTrimView(LoginRequiredMixin, View):
    """Uploads and saves a precision audio clip with sub-second offsets (e.g. 13.4s)."""

    @transaction.atomic
    def post(self, request):
        title = request.POST.get('title', '').strip() or "Untitled Walk-Up Track"
        audio_file = request.FILES.get('audio_file')
        track_type = request.POST.get('track_type', 'player_walkup')
        team_id = request.POST.get('team_id')

        try:
            start_seconds = round(float(request.POST.get('start_seconds', 0.0)), 2)
        except (ValueError, TypeError):
            start_seconds = 0.0

        try:
            duration_seconds = round(float(request.POST.get('duration_seconds', 12.0)), 2)
        except (ValueError, TypeError):
            duration_seconds = 12.0

        duration_seconds = max(1.0, min(duration_seconds, 25.0))
        is_public = request.POST.get('is_public_jukebox') == 'on'

        source_track_id = request.POST.get('source_track_id')
        save_mode = request.POST.get('save_mode', 'copy')
        source_obj = get_object_or_404(AudioTrack, id=source_track_id) if source_track_id else None
        source_file_to_keep = None

        segments_raw = request.POST.get('segments_json', '').strip()
        if segments_raw:
            try:
                segments = json.loads(segments_raw)
            except json.JSONDecodeError:
                messages.error(request, "Invalid splice segment data.")
                return redirect('audio_studio')
            splice_files = request.FILES.getlist('splice_files')
            if not splice_files and audio_file:
                splice_files = [audio_file]
            try:
                mp3_bytes, total_dur = splice_audio_segments(splice_files, segments)
            except (ValueError, RuntimeError) as exc:
                messages.error(request, str(exc))
                return redirect('audio_studio')
            if len(splice_files) == 1:
                source_file_to_keep = splice_files[0]
            safe_name = f"{slugify(title) or 'walkup-mix'}.mp3"
            audio_file = ContentFile(mp3_bytes, name=safe_name)
            start_seconds = 0.0
            duration_seconds = max(1.0, min(total_dur, 30.0))
        else:
            raw_source = audio_file or (
                (source_obj.source_audio_file or source_obj.audio_file) if source_obj else None
            )
            if not raw_source:
                messages.error(request, "Audio file is required to save a walk-up or intro anthem.")
                return redirect('audio_studio')

            if is_ffmpeg_available():
                try:
                    if audio_file:
                        source_file_to_keep = audio_file
                    elif source_obj and source_obj.source_audio_file:
                        source_file_to_keep = source_obj.source_audio_file
                    elif source_obj:
                        source_file_to_keep = source_obj.audio_file

                    opened = False
                    if hasattr(raw_source, 'open') and getattr(raw_source, 'closed', False):
                        raw_source.open('rb')
                        opened = True
                    try:
                        mp3_bytes, total_dur = splice_audio_segments(
                            [raw_source],
                            [{'file_index': 0, 'start_sec': start_seconds, 'end_sec': start_seconds + duration_seconds}],
                        )
                    finally:
                        if opened and hasattr(raw_source, 'close'):
                            raw_source.close()

                    safe_name = f"{slugify(title) or 'walkup-cut'}.mp3"
                    audio_file = ContentFile(mp3_bytes, name=safe_name)
                    duration_seconds = max(1.0, min(total_dur, 30.0))
                except (ValueError, RuntimeError):
                    if not audio_file and source_obj:
                        audio_file = source_obj.audio_file
            elif not audio_file and source_obj:
                audio_file = source_obj.audio_file

        if not audio_file:
            messages.error(request, "Audio file is required to save a walk-up or intro anthem.")
            return redirect('audio_studio')

        team = None
        if track_type == 'team_intro' and team_id:
            team = get_object_or_404(Team, id=team_id)
            if not (request.user.can_manage_league(team.league) or team.captain_id == request.user.id or request.user.is_overall_commissioner):
                messages.error(request, "Permission denied to set intro anthem for this team.")
                return redirect('audio_studio')

        can_overwrite = (
            source_obj is not None
            and save_mode == 'overwrite'
            and (
                source_obj.user_id == request.user.id
                or request.user.is_overall_commissioner
                or getattr(request.user, 'is_league_admin', False)
            )
        )
        if can_overwrite:
            track = source_obj
            track.track_type = track_type
            track.title = title
            track.audio_file = audio_file
            if source_file_to_keep and not track.source_audio_file:
                track.source_audio_file = source_file_to_keep
            track.start_seconds = start_seconds
            track.duration_seconds = duration_seconds
            track.team = team
            track.is_public_jukebox = is_public
            track.save()
        else:
            track = AudioTrack.objects.create(
                track_type=track_type,
                title=title,
                audio_file=audio_file,
                source_audio_file=source_file_to_keep,
                start_seconds=start_seconds,
                duration_seconds=duration_seconds,
                user=request.user if track_type == 'player_walkup' else None,
                team=team,
                status='approved',
                is_active=True,
                is_public_jukebox=is_public,
            )

        if track_type == 'player_walkup':
            request.user.active_walkup_track = track
            request.user.walkup_song_title = title
            request.user.walkup_song_file = track.audio_file
            request.user.walkup_start_seconds = 0 if track.source_audio_file else int(start_seconds)
            request.user.walkup_duration_seconds = int(duration_seconds)
            request.user.save(update_fields=[
                'active_walkup_track', 'walkup_song_title', 'walkup_song_file',
                'walkup_start_seconds', 'walkup_duration_seconds'
            ])
            messages.success(request, f"✓ Saved & activated walk-up cut: '{title}' ({duration_seconds}s)!")
            return redirect('audio_studio')
        else:
            team.intro_track = track
            team.save(update_fields=['intro_track'])
            messages.success(request, f"✓ Saved & activated official Team Intro Anthem for {team.name} ({duration_seconds}s)!")
            return redirect(f"/profile/audio-studio/?tab=team_anthems&team_id={team.id}")


class AudioSetActiveView(LoginRequiredMixin, View):
    """1-Tap activation of a saved walk-up cut or team intro."""

    def post(self, request, track_id: int):
        track = get_object_or_404(AudioTrack, id=track_id)
        if track.is_vetoed:
            messages.error(request, f"Cannot activate vetoed track: {track.veto_reason or 'Marked inappropriate'}")
            return redirect('audio_studio')

        target_team_id = request.POST.get('team_id')
        if track.track_type == 'team_intro' or target_team_id:
            team = get_object_or_404(Team, id=target_team_id or track.team_id)
            if not (request.user.can_manage_league(team.league) or team.captain_id == request.user.id or request.user.is_overall_commissioner):
                messages.error(request, "Permission denied to update anthem for this team.")
                return redirect('audio_studio')
            team.intro_track = track
            team.save(update_fields=['intro_track'])
            messages.success(request, f"✓ Set active Team Intro Anthem for {team.name}: '{track.title}'")
            return redirect(f"/profile/audio-studio/?tab=team_anthems&team_id={team.id}")
        else:
            if track.user_id != request.user.id and not request.user.is_overall_commissioner:
                messages.error(request, "You can only activate your own walk-up tracks.")
                return redirect('audio_studio')
            request.user.active_walkup_track = track
            request.user.walkup_song_title = track.title
            request.user.walkup_song_file = track.audio_file
            request.user.walkup_start_seconds = int(track.start_seconds)
            request.user.walkup_duration_seconds = int(track.duration_seconds)
            request.user.save(update_fields=[
                'active_walkup_track', 'walkup_song_title', 'walkup_song_file',
                'walkup_start_seconds', 'walkup_duration_seconds'
            ])
            messages.success(request, f"✓ Activated walk-up song: '{track.title}' ({track.duration_seconds:.1f}s)!")
            return redirect('audio_studio')


class AudioAdoptJukeboxView(LoginRequiredMixin, View):
    """1-Click adoption of an existing pre-cleared track from the League Jukebox."""

    @transaction.atomic
    def post(self, request, track_id: int):
        source = get_object_or_404(AudioTrack, id=track_id, is_public_jukebox=True, status='approved')
        as_team_id = request.POST.get('team_id')

        if as_team_id:
            team = get_object_or_404(Team, id=as_team_id)
            if not (request.user.can_manage_league(team.league) or team.captain_id == request.user.id or request.user.is_overall_commissioner):
                messages.error(request, "Permission denied to set intro anthem for this team.")
                return redirect('audio_studio')
            team.intro_track = source
            team.save(update_fields=['intro_track'])
            messages.success(request, f"✓ Adopted '{source.title}' as official Team Intro Anthem for {team.name}!")
            return redirect(f"/profile/audio-studio/?tab=team_anthems&team_id={team.id}")
        else:
            # Clone reference for player
            clone = AudioTrack.objects.create(
                track_type='player_walkup',
                title=source.title,
                audio_file=source.audio_file,
                start_seconds=source.start_seconds,
                duration_seconds=source.duration_seconds,
                user=request.user,
                status='approved',
                is_active=True,
                is_public_jukebox=False,
            )
            request.user.active_walkup_track = clone
            request.user.walkup_song_title = clone.title
            request.user.walkup_song_file = clone.audio_file
            request.user.walkup_start_seconds = int(clone.start_seconds)
            request.user.walkup_duration_seconds = int(clone.duration_seconds)
            request.user.save(update_fields=[
                'active_walkup_track', 'walkup_song_title', 'walkup_song_file',
                'walkup_start_seconds', 'walkup_duration_seconds'
            ])
            messages.success(request, f"⚡ Successfully adopted '{source.title}' as your active walk-up song!")
            return redirect('audio_studio')


class AudioVetoView(LoginRequiredMixin, View):
    """Official veto and replacement moderation by coaches, referees, and commissioners."""

    @transaction.atomic
    def post(self, request, track_id: int):
        track = get_object_or_404(AudioTrack.objects.select_related('user', 'team'), id=track_id)
        reason = request.POST.get('veto_reason', '').strip() or "Deemed unedifying or inappropriate for church league."
        replacement_id = request.POST.get('replacement_track_id')

        # Check authorization
        can_veto = (
            request.user.is_overall_commissioner
            or (track.user and request.user.captained_teams.filter(players=track.user).exists())
            or (track.team and (track.team.captain_id == request.user.id or request.user.can_manage_league(track.team.league)))
            or getattr(request.user, 'is_referee', False)
            or getattr(request.user, 'is_league_admin', False)
            or getattr(request.user, 'is_church_admin', False)
        )

        if not can_veto:
            messages.error(request, "You do not have permission to moderate or veto this audio track.")
            return redirect('audio_studio')

        replacement = None
        if replacement_id:
            replacement = AudioTrack.objects.filter(id=replacement_id, status='approved').first()

        track.status = 'vetoed'
        track.vetoed_by = request.user
        track.vetoed_at = timezone.now()
        track.veto_reason = reason
        track.replacement_track = replacement
        track.is_public_jukebox = False
        track.save(update_fields=[
            'status', 'vetoed_by', 'vetoed_at', 'veto_reason', 'replacement_track', 'is_public_jukebox'
        ])

        msg = f"🚫 Track '{track.title}' has been vetoed. Reason: {reason}"
        if replacement:
            msg += f" (Assigned replacement: '{replacement.title}')"
        messages.warning(request, msg)
        return redirect('audio_studio')


class AudioDeleteView(LoginRequiredMixin, View):
    """Deletes an audio track owned by user."""

    def post(self, request, track_id: int):
        track = get_object_or_404(AudioTrack, id=track_id)
        is_owner = track.user_id == request.user.id
        is_team_coach = track.team and track.team.captain_id == request.user.id
        is_admin = request.user.is_overall_commissioner

        if not (is_owner or is_team_coach or is_admin):
            messages.error(request, "Permission denied to delete this track.")
            return redirect('audio_studio')

        title = track.title
        track.delete()
        messages.success(request, f"Deleted audio track: '{title}'.")
        return redirect('audio_studio')


class AudioRenameTrackView(LoginRequiredMixin, View):
    """Renames an existing walk-up or team intro track."""

    def post(self, request, track_id: int):
        track = get_object_or_404(AudioTrack, id=track_id)
        is_owner = track.user_id == request.user.id
        is_team_coach = track.team and track.team.captain_id == request.user.id
        is_admin = request.user.is_overall_commissioner or getattr(request.user, 'is_league_admin', False)

        if not (is_owner or is_team_coach or is_admin):
            messages.error(request, "Permission denied to rename this track.")
            return redirect('audio_studio')

        new_title = request.POST.get('title', '').strip()
        if not new_title:
            messages.error(request, "Track title cannot be empty.")
            return redirect('audio_studio')

        track.title = new_title[:160]
        track.save(update_fields=['title'])
        if request.user.active_walkup_track_id == track.id:
            request.user.walkup_song_title = track.title
            request.user.save(update_fields=['walkup_song_title'])

        messages.success(request, f"Renamed track to '{track.title}'.")
        return redirect('audio_studio')


class AudioTranscodePreviewView(LoginRequiredMixin, View):
    """Transcodes .m4a / ALAC / unsupported audio files to MP3 on the fly for browser waveform preview."""

    def post(self, request):
        audio_file = request.FILES.get('audio_file')
        if not audio_file:
            return JsonResponse({'error': 'No audio file provided.'}, status=400)
        try:
            mp3_bytes = transcode_to_mp3(audio_file)
        except (ValueError, RuntimeError) as exc:
            return JsonResponse({'error': str(exc)}, status=400)
        return HttpResponse(mp3_bytes, content_type='audio/mpeg')
