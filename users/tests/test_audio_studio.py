"""
Unit tests for Precision Walk-Up Audio Studio, Sub-Second Dual Sliders (13.4s),
Team Intro Anthems for All Sports, Coach & Official Veto Moderation, and Jukebox.
"""
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.models import Church
from leagues.models import League, Season, Team
from users.models import AudioTrack, CustomUser


class TestAudioStudioSuite(TestCase):
    def setUp(self):
        self.church = Church.objects.create(name="Hope Fellowship Church", city="Spartanburg", state="SC")
        self.admin = CustomUser.objects.create_user(
            username="commish_admin",
            password="pass123",
            role="admin",
            church=self.church
        )
        self.coach = CustomUser.objects.create_user(
            username="coach_tim",
            password="pass123",
            role="coach",
            church=self.church
        )
        self.player1 = CustomUser.objects.create_user(
            username="player_sam",
            password="pass123",
            role="player",
            church=self.church
        )
        self.player2 = CustomUser.objects.create_user(
            username="player_dave",
            password="pass123",
            role="player",
            church=self.church
        )

        self.league = League.objects.create(name="Community Church League", sport="softball", admin=self.admin)
        self.season = Season.objects.create(
            league=self.league,
            name="Spring 2026",
            start_date=timezone.localdate(),
            end_date=timezone.localdate() + timezone.timedelta(days=90),
            current=True
        )
        self.team = Team.objects.create(
            name="Grace Warriors",
            league=self.league,
            season=self.season,
            church=self.church,
            captain=self.coach
        )
        self.team.players.add(self.player1)

        self.sample_audio = SimpleUploadedFile("song.mp3", b"dummy audio content", content_type="audio/mpeg")

    def test_audio_track_creation_and_precision_subsecond_timing(self):
        """Audio track stores exact floating-point offsets (e.g. 13.4s) and updates active walkup."""
        track = AudioTrack.objects.create(
            user=self.player1,
            title="Survivor - Eye of the Tiger",
            audio_file=self.sample_audio,
            start_seconds=45.2,
            duration_seconds=13.4,
            status='approved',
            is_active=True,
            is_public_jukebox=True
        )
        self.player1.active_walkup_track = track
        self.player1.save()

        # Check sub-second precision end point
        self.assertEqual(track.end_seconds, 58.6)

        # Check player.get_active_walkup()
        walkup = self.player1.get_active_walkup()
        self.assertEqual(walkup['title'], "Survivor - Eye of the Tiger")
        self.assertEqual(walkup['start'], 45.2)
        self.assertEqual(walkup['duration'], 13.4)
        self.assertFalse(walkup['is_vetoed'])
        self.assertTrue(walkup['url'].endswith('.mp3'))
        self.assertIn('song', walkup['url'])

    def test_team_intro_anthem_assignment(self):
        """Team intro anthems across all sports can be clipped and assigned to teams."""
        anthem = AudioTrack.objects.create(
            team=self.team,
            track_type='team_intro',
            title="Warriors Stadium Anthem",
            audio_file=self.sample_audio,
            start_seconds=10.0,
            duration_seconds=18.5,
            status='approved'
        )
        self.team.intro_track = anthem
        self.team.save()

        intro = self.team.get_active_intro()
        self.assertEqual(intro['title'], "Warriors Stadium Anthem")
        self.assertEqual(intro['start'], 10.0)
        self.assertEqual(intro['duration'], 18.5)
        self.assertFalse(intro['is_vetoed'])

    def test_coach_veto_permission_and_silencing(self):
        """Coaches can veto unedifying songs for players on their roster, immediately silencing them."""
        track = AudioTrack.objects.create(
            user=self.player1,
            title="Questionable Song",
            audio_file=self.sample_audio,
            start_seconds=0.0,
            duration_seconds=12.0,
            status='approved',
            is_public_jukebox=True
        )
        self.player1.active_walkup_track = track
        self.player1.save()

        # Coach submits veto
        self.client.force_login(self.coach)
        url = reverse('audio_veto', kwargs={'track_id': track.id})
        resp = self.client.post(url, {
            'veto_reason': "Inappropriate and explicit lyrics."
        })
        self.assertEqual(resp.status_code, 302)

        track.refresh_from_db()
        self.assertTrue(track.is_vetoed)
        self.assertEqual(track.vetoed_by, self.coach)
        self.assertEqual(track.veto_reason, "Inappropriate and explicit lyrics.")
        self.assertFalse(track.is_public_jukebox)

        # Silenced during match play
        walkup = self.player1.get_active_walkup()
        self.assertTrue(walkup['is_vetoed'])
        self.assertEqual(walkup['url'], "")  # Silenced
        self.assertEqual(walkup['veto_reason'], "Inappropriate and explicit lyrics.")

    def test_coach_veto_with_replacement_track(self):
        """Coach can veto a track and assign an approved replacement track."""
        bad_track = AudioTrack.objects.create(
            user=self.player1,
            title="Bad Lyrics Song",
            audio_file=self.sample_audio,
            start_seconds=0.0,
            duration_seconds=12.0,
            status='approved'
        )
        self.player1.active_walkup_track = bad_track
        self.player1.save()

        good_replacement = AudioTrack.objects.create(
            title="Approved Christian Rock Anthem",
            audio_file=self.sample_audio,
            start_seconds=15.0,
            duration_seconds=14.0,
            status='approved'
        )

        self.client.force_login(self.coach)
        url = reverse('audio_veto', kwargs={'track_id': bad_track.id})
        resp = self.client.post(url, {
            'veto_reason': "Not suitable for church ballpark.",
            'replacement_track_id': good_replacement.id
        })
        self.assertEqual(resp.status_code, 302)

        bad_track.refresh_from_db()
        self.assertTrue(bad_track.is_vetoed)
        self.assertEqual(bad_track.replacement_track, good_replacement)

        # Player walkup effectively returns the replacement track
        walkup = self.player1.get_active_walkup()
        self.assertFalse(walkup['is_vetoed'])
        self.assertEqual(walkup['title'], "Approved Christian Rock Anthem")
        self.assertEqual(walkup['start'], 15.0)
        self.assertEqual(walkup['duration'], 14.0)

    def test_unauthorized_player_cannot_veto(self):
        """Random players cannot veto songs of other players."""
        track = AudioTrack.objects.create(
            user=self.player1,
            title="Player 1 Track",
            audio_file=self.sample_audio,
            start_seconds=0.0,
            duration_seconds=12.0,
            status='approved'
        )
        self.client.force_login(self.player2)  # Unrelated player
        url = reverse('audio_veto', kwargs={'track_id': track.id})
        resp = self.client.post(url, {'veto_reason': "I don't like it."})
        self.assertEqual(resp.status_code, 302)

        track.refresh_from_db()
        self.assertFalse(track.is_vetoed)
        self.assertEqual(track.status, 'approved')

    def test_jukebox_adoption(self):
        """Players can adopt approved tracks from the Jukebox with 1 click without uploading files."""
        public_track = AudioTrack.objects.create(
            title="TobyMac - Feel It",
            audio_file=self.sample_audio,
            start_seconds=22.4,
            duration_seconds=13.4,
            status='approved',
            is_public_jukebox=True
        )

        self.client.force_login(self.player2)
        url = reverse('audio_adopt_jukebox', kwargs={'track_id': public_track.id})
        resp = self.client.post(url)
        self.assertEqual(resp.status_code, 302)

        self.player2.refresh_from_db()
        self.assertIsNotNone(self.player2.active_walkup_track)
        self.assertEqual(self.player2.active_walkup_track.title, "TobyMac - Feel It")
        self.assertEqual(self.player2.active_walkup_track.duration_seconds, 13.4)

    def test_audio_studio_view_renders(self):
        """Audio Studio dashboard renders 200 OK with tabs and user context."""
        self.client.force_login(self.player1)
        resp = self.client.get(reverse('audio_studio'))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Ballpark Audio Studio")
        self.assertContains(resp, "League Jukebox")

    def test_splice_audio_segments_validation_and_ffmpeg_pipeline(self):
        """splice_audio_segments validates segment bounds and invokes ffmpeg concat."""
        from unittest.mock import patch, MagicMock
        from django.core.files.uploadedfile import SimpleUploadedFile
        from users.services.audio_studio_service import splice_audio_segments

        f1 = SimpleUploadedFile("intro.mp3", b"ID3dummy1", content_type="audio/mpeg")
        with self.assertRaises(ValueError):
            splice_audio_segments([f1], [{"file_index": 0, "start_sec": 0, "end_sec": 35}])

        with patch("users.services.audio_studio_service.is_ffmpeg_available", return_value=True), \
             patch("users.services.audio_studio_service.subprocess.run") as mock_run:
            def _fake_ffmpeg(cmd, **kwargs):
                out_file = cmd[-1]
                with open(out_file, "wb") as fh:
                    fh.write(b"ID3spliced")
                res = MagicMock()
                res.returncode = 0
                return res

            mock_run.side_effect = _fake_ffmpeg
            out_bytes, total_dur = splice_audio_segments(
                [f1],
                [
                    {"file_index": 0, "start_sec": 1.0, "end_sec": 5.0, "fade_in": True, "fade_out": False},
                    {"file_index": 0, "start_sec": 10.0, "end_sec": 14.5, "fade_in": False, "fade_out": True},
                ],
            )
            self.assertEqual(out_bytes, b"ID3spliced")
            self.assertEqual(total_dur, 8.5)
            mock_run.assert_called_once()

    def test_splice_upload_view_integration(self):
        """AudioUploadTrimView accepts segments_json + splice_files and creates an active AudioTrack."""
        import json
        from unittest.mock import patch
        from django.core.files.uploadedfile import SimpleUploadedFile

        self.client.force_login(self.player1)
        f1 = SimpleUploadedFile("clip1.mp3", b"ID3clip1", content_type="audio/mpeg")
        with patch("users.views.audio_studio_views.splice_audio_segments", return_value=(b"ID3mixed", 9.5)):
            resp = self.client.post(reverse('audio_upload_trim'), {
                'title': 'Walkup Mashup',
                'track_type': 'player_walkup',
                'is_public_jukebox': 'on',
                'splice_files': [f1],
                'segments_json': json.dumps([{'file_index': 0, 'start_sec': 0.0, 'end_sec': 9.5}]),
            })
        self.assertEqual(resp.status_code, 302)
        self.player1.refresh_from_db()
        self.assertIsNotNone(self.player1.active_walkup_track)
        self.assertEqual(self.player1.active_walkup_track.title, 'Walkup Mashup')
        self.assertEqual(self.player1.active_walkup_track.duration_seconds, 9.5)

    def test_rename_and_retrim_overwrite_vs_copy(self):
        """Players can rename their track and re-trim either in-place (overwrite) or as a new copy."""
        self.client.force_login(self.player1)
        track = AudioTrack.objects.create(
            user=self.player1,
            title="Original Cut",
            audio_file=self.sample_audio,
            start_seconds=5.0,
            duration_seconds=10.0,
            status='approved',
            is_public_jukebox=True,
        )
        self.player1.active_walkup_track = track
        self.player1.save(update_fields=['active_walkup_track'])

        # Rename
        resp = self.client.post(reverse('audio_rename_track', kwargs={'track_id': track.id}), {'title': 'Renamed Cut'})
        self.assertEqual(resp.status_code, 302)
        track.refresh_from_db()
        self.player1.refresh_from_db()
        self.assertEqual(track.title, 'Renamed Cut')
        self.assertEqual(self.player1.walkup_song_title, 'Renamed Cut')

        # Overwrite re-trim keeps same track ID
        before_count = AudioTrack.objects.filter(user=self.player1).count()
        self.client.post(reverse('audio_upload_trim'), {
            'source_track_id': track.id,
            'save_mode': 'overwrite',
            'title': 'Renamed Cut',
            'track_type': 'player_walkup',
            'start_seconds': '12.5',
            'duration_seconds': '14.0',
        })
        self.assertEqual(AudioTrack.objects.filter(user=self.player1).count(), before_count)
        track.refresh_from_db()
        self.assertEqual(track.start_seconds, 12.5)
        self.assertEqual(track.duration_seconds, 14.0)

        # Copy re-trim creates a new track
        self.client.post(reverse('audio_upload_trim'), {
            'source_track_id': track.id,
            'save_mode': 'copy',
            'title': 'Renamed Cut (Alt)',
            'track_type': 'player_walkup',
            'start_seconds': '20.0',
            'duration_seconds': '8.0',
        })
        self.assertEqual(AudioTrack.objects.filter(user=self.player1).count(), before_count + 1)
