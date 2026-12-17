from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse

from leagues.models.voice_announcer import VoicePack, SoundboardEffect
from leagues.services.voice_announcer_service import VoiceAnnouncerService, generate_synthesized_fx_wav
from users.models import CustomUser


class VoicePacksAdminTests(TestCase):
    def setUp(self):
        self.admin = CustomUser.objects.create_user(
            username='vp_admin',
            email='vp_admin@example.com',
            password='password123',
            role='admin',
            is_staff=True,
            is_superuser=True,
        )
        self.client.force_login(self.admin)

    def test_voice_pack_list_unifies_sport_tabs_and_formats_labels(self):
        VoicePack.objects.create(
            name='John Madden (Boom Edition)',
            slug='madden_test',
            sport='flag_football',
            is_default=True,
        )
        VoicePack.objects.create(
            name='Bob Uecker',
            slug='uecker_test',
            sport='softball',
            is_default=True,
        )

        resp = self.client.get(reverse('voice_pack_list'))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Default for Flag Football')
        self.assertNotContains(resp, 'Flag_Football')
        self.assertContains(resp, 'Softball Announcer Packs')
        self.assertContains(resp, 'Flag Football Soundboard Drawer')
        self.assertNotContains(resp, 'Press Box Soundboard (')
        self.assertNotContains(resp, 'Import Softball Pack')
        self.assertNotContains(resp, 'Dugout Console')
        self.assertContains(resp, 'Live Console')
        self.assertContains(resp, 'id="fxWaveformPanel"')

    def test_soundboard_effect_create_multi_sport_and_duplicate_slug(self):
        wav_bytes = generate_synthesized_fx_wav('organ_charge', duration_sec=0.5)
        upload1 = SimpleUploadedFile('horn.wav', wav_bytes, content_type='audio/wav')
        upload2 = SimpleUploadedFile('horn2.wav', wav_bytes, content_type='audio/wav')

        url = reverse('soundboard_effect_create')
        resp1 = self.client.post(url, {
            'name': 'Airhorn Blast',
            'category': 'celebration',
            'icon': '📣',
            'hotkey': 'a',
            'sports': ['softball', 'basketball'],
            'start_time': '0.10',
            'end_time': '0.45',
            'audio_file': upload1,
        })
        self.assertEqual(resp1.status_code, 302)

        resp2 = self.client.post(url, {
            'name': 'Airhorn Blast',
            'category': 'celebration',
            'icon': '📣',
            'hotkey': 'b',
            'loop_mode': 'on',
            'sports': ['flag_football'],
            'audio_file': upload2,
        })
        self.assertEqual(resp2.status_code, 302)

        effects = list(SoundboardEffect.objects.filter(name='Airhorn Blast').order_by('id'))
        self.assertEqual(len(effects), 2)
        self.assertEqual(effects[0].slug, 'airhorn-blast')
        self.assertEqual(effects[0].hotkey, 'A')
        self.assertEqual(effects[0].sports, ['softball', 'basketball'])
        self.assertAlmostEqual(effects[0].audio_duration, 0.35, places=2)
        self.assertEqual(effects[1].slug, 'airhorn-blast-2')
        self.assertEqual(effects[1].sports, ['flag_football'])
        self.assertTrue(effects[1].loop_mode)

    def test_soundboard_effect_update_sports_and_catalog_filtering(self):
        wav_bytes = generate_synthesized_fx_wav('organ_charge', duration_sec=0.5)
        fx = SoundboardEffect.objects.create(
            name='Buzzer Beater',
            slug='buzzer-beater',
            sports=['basketball'],
            audio_file=SimpleUploadedFile('buzzer.wav', wav_bytes, content_type='audio/wav'),
        )

        # Initially only in basketball catalog, not softball
        bball_slugs = {item['slug'] for item in VoiceAnnouncerService.get_soundboard_catalog(sport='basketball')}
        softball_slugs = {item['slug'] for item in VoiceAnnouncerService.get_soundboard_catalog(sport='softball')}
        self.assertIn('buzzer-beater', bball_slugs)
        self.assertNotIn('buzzer-beater', softball_slugs)
        self.assertNotIn('boomshakalaka', softball_slugs)
        self.assertIn('boomshakalaka', bball_slugs)

        # Update sports to include volleyball as well
        resp = self.client.post(reverse('soundboard_effect_update_sports', args=[fx.id]), {
            'sports': ['basketball', 'volleyball'],
            'return_tab': 'volleyball',
        })
        self.assertEqual(resp.status_code, 302)
        fx.refresh_from_db()
        self.assertEqual(fx.sports, ['basketball', 'volleyball'])

        vball_slugs = {item['slug'] for item in VoiceAnnouncerService.get_soundboard_catalog(sport='volleyball')}
        self.assertIn('buzzer-beater', vball_slugs)

    def test_soundboard_effect_delete(self):
        wav_bytes = generate_synthesized_fx_wav('organ_charge', duration_sec=0.5)
        fx = SoundboardEffect.objects.create(
            name='Temp Stinger',
            slug='temp-stinger',
            sports=['softball'],
            audio_file=SimpleUploadedFile('temp.wav', wav_bytes, content_type='audio/wav'),
        )
        resp = self.client.post(reverse('soundboard_effect_delete', args=[fx.id]), {'return_tab': 'softball'})
        self.assertEqual(resp.status_code, 302)
        self.assertFalse(SoundboardEffect.objects.filter(id=fx.id).exists())

    def test_voice_pack_delete(self):
        pack = VoicePack.objects.create(
            name='Delete Me Pack',
            slug='delete-me-pack',
            sport='basketball',
        )
        resp = self.client.post(reverse('voice_pack_delete', args=[pack.id]))
        self.assertEqual(resp.status_code, 302)
        self.assertFalse(VoicePack.objects.filter(id=pack.id).exists())
