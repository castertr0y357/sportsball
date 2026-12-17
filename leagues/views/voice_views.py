from __future__ import annotations
from django.contrib import messages
from django.contrib.auth.mixins import UserPassesTestMixin
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.text import slugify
from django.views.generic import View

from leagues.models.voice_announcer import VoicePack, SoundboardEffect
from leagues.services.voice_announcer_service import VoiceAnnouncerService
from users.services.audio_studio_service import is_ffmpeg_available, splice_audio_segments


_SPORT_DISPLAY_MAP = {
    'softball': 'Softball',
    'baseball': 'Baseball',
    'basketball': 'Basketball',
    'flag_football': 'Flag Football',
    'soccer': 'Soccer',
    'volleyball': 'Volleyball',
    'pickleball': 'Pickleball',
    'cornhole': 'Cornhole',
    'all': 'All Sports',
    'unassigned': 'Unassigned',
}

_VALID_SOUNDBOARD_SPORTS = {code for code, _ in SoundboardEffect.SPORT_CHOICES}


def _sport_display_label(sport_code: str) -> str:
    code = (sport_code or '').strip().lower()
    if code in _SPORT_DISPLAY_MAP:
        return _SPORT_DISPLAY_MAP[code]
    return code.replace('_', ' ').title() or 'Other'


def _extract_valid_sports(post_data) -> list[str]:
    seen: set[str] = set()
    cleaned: list[str] = []
    for raw in post_data.getlist('sports'):
        code = raw.strip().lower()
        if code in _VALID_SOUNDBOARD_SPORTS and code not in seen:
            seen.add(code)
            cleaned.append(code)
    return cleaned


class SuperuserOrAdminRequiredMixin(UserPassesTestMixin):
    def test_func(self):
        user = self.request.user
        return user.is_authenticated and (user.is_superuser or user.role in ('admin', 'league_admin', 'committee'))


class VoicePackListView(SuperuserOrAdminRequiredMixin, View):
    """Admin dashboard to view voice packs and soundboard effects unified under per-sport tabs."""

    def get(self, request):
        VoiceAnnouncerService.ensure_default_soundboard_seeded()
        voice_packs = list(VoicePack.objects.prefetch_related('clips').all().order_by('sport', 'name'))
        soundboard_effects = list(SoundboardEffect.objects.all().order_by('display_order', 'name'))

        # Group packs & effects by configured sport, preserving canonical sport order first
        ordered_codes = [code for code, _ in SoundboardEffect.SPORT_CHOICES]
        for pack in voice_packs:
            code = (pack.sport or 'all').strip().lower()
            if code not in ordered_codes:
                ordered_codes.append(code)

        sport_tabs: list[dict] = []
        for code in ordered_codes:
            packs_for_sport = []
            for pack in voice_packs:
                if (pack.sport or 'all').strip().lower() == code:
                    pack.sport_label = _sport_display_label(pack.sport)
                    packs_for_sport.append(pack)

            effects_for_sport = []
            for fx in soundboard_effects:
                fx_sports = [s.lower() for s in (fx.sports or [])]
                if code in fx_sports:
                    effects_for_sport.append(fx)

            if packs_for_sport or effects_for_sport:
                sport_tabs.append({
                    'sport': code,
                    'label': _sport_display_label(code),
                    'packs': packs_for_sport,
                    'effects': effects_for_sport,
                })

        unassigned_effects = [fx for fx in soundboard_effects if not (fx.sports or [])]
        if unassigned_effects:
            sport_tabs.append({
                'sport': 'unassigned',
                'label': 'Unassigned',
                'packs': [],
                'effects': unassigned_effects,
            })

        # Annotate human-readable sport labels on each effect once
        for fx in soundboard_effects:
            fx.sport_labels = [_sport_display_label(s) for s in (fx.sports or [])]
            fx.sports_csv = ",".join(fx.sports or [])

        requested_tab = (request.GET.get('tab') or '').strip().lower()
        valid_tabs = {tab['sport'] for tab in sport_tabs}
        default_tab = sport_tabs[0]['sport'] if sport_tabs else 'softball'
        active_tab = requested_tab if requested_tab in valid_tabs else default_tab

        return render(request, 'leagues/voice_packs_admin.html', {
            'sport_tabs': sport_tabs,
            'sport_choices': SoundboardEffect.SPORT_CHOICES,
            'category_choices': SoundboardEffect.CATEGORY_CHOICES,
            'active_tab': active_tab,
        })


class VoicePackUploadZipView(SuperuserOrAdminRequiredMixin, View):
    """Handles bulk ZIP archive upload for registering complete multi-clip Voice Packs."""

    def post(self, request):
        name = request.POST.get('name', '').strip()
        sport = request.POST.get('sport', 'softball')
        author = request.POST.get('author', '').strip()
        is_default = bool(request.POST.get('is_default'))
        zip_file = request.FILES.get('zip_file')

        if not name or not zip_file:
            messages.error(request, "Both a Voice Pack Name and a ZIP file are required.")
            return redirect('voice_pack_list')

        try:
            pack = VoiceAnnouncerService.import_voice_pack_from_zip(
                zip_source=zip_file,
                name=name,
                sport=sport,
                author=author,
                is_default=is_default,
            )
            clip_count = pack.clips.count()
            messages.success(request, f"Successfully created Voice Pack '{pack.name}' with {clip_count} audio clips!")
            return redirect(f"{reverse('voice_pack_list')}?tab={pack.sport}")
        except Exception as e:
            messages.error(request, f"Failed to ingest ZIP archive: {e}")

        return redirect('voice_pack_list')


class ToggleVoicePackDefaultView(SuperuserOrAdminRequiredMixin, View):
    """Sets a Voice Pack as the default announcer for its sport."""

    def post(self, request, pack_id: int):
        pack = get_object_or_404(VoicePack, id=pack_id)
        pack.is_default = not pack.is_default
        pack.save()
        status_text = "now default" if pack.is_default else "no longer default"
        messages.success(request, f"Voice Pack '{pack.name}' is {status_text} for {_sport_display_label(pack.sport)}.")
        return redirect(f"{reverse('voice_pack_list')}?tab={pack.sport}")


class VoicePackDeleteView(SuperuserOrAdminRequiredMixin, View):
    """Deletes a Voice Pack and its associated clips."""

    def post(self, request, pack_id: int):
        pack = get_object_or_404(VoicePack, id=pack_id)
        pack_name = pack.name
        pack_sport = pack.sport
        pack.delete()
        messages.success(request, f"Deleted Voice Pack '{pack_name}'.")
        return redirect(f"{reverse('voice_pack_list')}?tab={pack_sport}")


class SoundboardEffectCreateView(SuperuserOrAdminRequiredMixin, View):
    """Creates a new Press Box Soundboard effect assigned to one or more sports."""

    def post(self, request):
        name = request.POST.get('name', '').strip()
        category = request.POST.get('category', 'chaos').strip() or 'chaos'
        icon = request.POST.get('icon', '').strip() or '🎵'
        hotkey = request.POST.get('hotkey', '').strip().upper()[:10]
        loop_mode = bool(request.POST.get('loop_mode'))
        sports = _extract_valid_sports(request.POST)
        audio_file = request.FILES.get('audio_file')

        if not name or not audio_file:
            messages.error(request, "Both an Effect Name and an Audio File are required.")
            return redirect('voice_pack_list')

        if not sports:
            messages.error(request, "Select at least one sport for this soundboard effect.")
            return redirect('voice_pack_list')

        base_slug = slugify(name) or 'soundboard-effect'
        slug = base_slug
        suffix = 2
        while SoundboardEffect.objects.filter(slug=slug).exists():
            slug = f"{base_slug}-{suffix}"
            suffix += 1

        audio_duration = 0.0
        try:
            start_raw = request.POST.get('start_time', '').strip()
            end_raw = request.POST.get('end_time', '').strip()
            if start_raw != '' and end_raw != '':
                start_sec = float(start_raw)
                end_sec = float(end_raw)
                if start_sec >= 0 and end_sec > start_sec:
                    audio_duration = round(end_sec - start_sec, 2)
                    if is_ffmpeg_available():
                        mp3_bytes, clipped_dur = splice_audio_segments(
                            [audio_file],
                            [{'file_index': 0, 'start_sec': start_sec, 'end_sec': end_sec}],
                            max_duration_sec=30.0,
                        )
                        audio_file = ContentFile(mp3_bytes, name=f"{slug}.mp3")
                        audio_duration = round(clipped_dur, 2)
        except (ValueError, RuntimeError) as exc:
            messages.error(request, f"Could not trim audio file: {exc}")
            return redirect('voice_pack_list')

        fx = SoundboardEffect(
            name=name,
            slug=slug,
            category=category,
            sports=sports,
            icon=icon[:20],
            hotkey=hotkey,
            loop_mode=loop_mode,
            audio_file=audio_file,
            audio_duration=audio_duration,
            display_order=SoundboardEffect.objects.count() + 1,
        )
        try:
            fx.full_clean()
            fx.save()
            messages.success(request, f"Added soundboard effect '{fx.name}'.")
            return redirect(f"{reverse('voice_pack_list')}?tab={sports[0]}")
        except ValidationError as exc:
            err_msg = "; ".join(exc.messages) if hasattr(exc, 'messages') else str(exc)
            messages.error(request, f"Could not add soundboard effect: {err_msg}")

        return redirect('voice_pack_list')


class SoundboardEffectUpdateSportsView(SuperuserOrAdminRequiredMixin, View):
    """Updates which sports a SoundboardEffect is enabled for."""

    def post(self, request, effect_id: int):
        fx = get_object_or_404(SoundboardEffect, id=effect_id)
        sports = _extract_valid_sports(request.POST)
        return_tab = (request.POST.get('return_tab') or '').strip().lower()

        if not sports:
            messages.error(request, "Select at least one sport for this soundboard effect.")
            return redirect(f"{reverse('voice_pack_list')}?tab={return_tab or 'softball'}")

        fx.sports = sports
        fx.save(update_fields=['sports'])
        messages.success(request, f"Updated sports for '{fx.name}'.")
        target_tab = return_tab if return_tab in sports else sports[0]
        return redirect(f"{reverse('voice_pack_list')}?tab={target_tab}")


class SoundboardEffectDeleteView(SuperuserOrAdminRequiredMixin, View):
    """Deletes a Press Box Soundboard effect."""

    def post(self, request, effect_id: int):
        fx = get_object_or_404(SoundboardEffect, id=effect_id)
        fx_name = fx.name
        return_tab = (request.POST.get('return_tab') or '').strip().lower()
        fx.delete()
        messages.success(request, f"Removed soundboard effect '{fx_name}'.")
        if return_tab:
            return redirect(f"{reverse('voice_pack_list')}?tab={return_tab}")
        return redirect('voice_pack_list')
