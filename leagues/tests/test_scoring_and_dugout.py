import json
from datetime import date, timedelta
from django.urls import reverse
from django.utils import timezone
from core.models import Church, Announcement
from users.models import CustomUser
from leagues.models import (
    League, Season, Team, SeasonRegistration, Game,
    LeagueVenue, PlayerDisciplinaryRecord, GameSportsmanshipRating,
    GameOfficialAssignment, GameLineupEntry
)
from stats.models import PlayerGameStat
from leagues.tests.base import BaseLeagueTestCase



class TestScoringAndDugoutCase(BaseLeagueTestCase):

    def test_score_entry_and_stat_leaderboard(self):
        game = Game.objects.create(
            season=self.season,
            team1=self.team1,
            team2=self.team2,
            date=timezone.now(),
            location="Gym A",
            status='scheduled',
        )
        self.team1.players.add(self.player_user)
        self.client.login(username="coach_user", password="password123")

        # Record score
        self.client.post(reverse('record_game_score', args=[game.id]), {
            'team1_score': 58,
            'team2_score': 54,
            'status': 'completed',
            'notes': 'Great fellowship game',
        })
        game.refresh_from_db()
        # Score submission immediately completes the game (post-game disputes handled via kebab modal)
        self.assertEqual(game.status, 'completed')
        self.assertTrue(game.score_confirmed)
        self.assertEqual(game.winner, self.team1)

        # Record player stat
        self.client.post(reverse('add_game_stat', args=[game.id]), {
            'player': self.player_user.id,
            'team': self.team1.id,
            'category': 'Points',
            'value': 26,
        })
        self.assertEqual(PlayerGameStat.objects.filter(player=self.player_user, category='Points').count(), 1)

        # Check leaderboard
        resp_lb = self.client.get(reverse('leaderboard') + f"?season={self.season.id}&category=Points")
        self.assertEqual(resp_lb.status_code, 200)
        self.assertContains(resp_lb, "player_user")
        self.assertContains(resp_lb, "26")


    def test_dugout_console_lineup_attendance_and_walkup_rotation(self):
        p2 = CustomUser.objects.create_user(
            username="batter_two",
            password="password123",
            role="player",
            walkup_song_title="Batter Two Anthem",
            walkup_start_seconds=5,
            walkup_duration_seconds=10,
        )
        p3 = CustomUser.objects.create_user(
            username="batter_three",
            password="password123",
            role="player",
            walkup_song_title="Batter Three Riff",
        )
        # Away team (team2) bats in Top of Inning 1
        self.team2.players.add(self.player_user, p2, p3)

        game = Game.objects.create(
            season=self.season,
            team1=self.team1,
            team2=self.team2,
            date=timezone.now(),
            location="Diamond 1",
            status='scheduled',
        )

        self.client.login(username="coach_user", password="password123")
        resp_console = self.client.get(reverse('dugout_console', args=[game.id]))
        self.assertEqual(resp_console.status_code, 200)
        game.refresh_from_db()
        self.assertEqual(game.current_batter, self.player_user)

        # Mark p2 as absent via 1-tap attendance check-in so they are skipped
        p2_entry = game.lineup_entries.get(team=self.team2, player=p2)
        resp_att = self.client.post(
            reverse('dugout_action', args=[game.id]),
            data={'action': 'toggle_attendance', 'entry_id': p2_entry.id},
            content_type='application/json',
        )
        self.assertEqual(resp_att.status_code, 200)
        p2_entry.refresh_from_db()
        self.assertFalse(p2_entry.is_present)

        # Trigger Next Batter -> should skip absent p2 and land on p3 with trigger_walkup=True
        resp_next = self.client.post(
            reverse('dugout_action', args=[game.id]),
            data={'action': 'next_batter'},
            content_type='application/json',
        )
        self.assertEqual(resp_next.status_code, 200)
        payload = resp_next.json()
        self.assertTrue(payload['trigger_walkup'])
        self.assertEqual(payload['current_batter']['name'], p3.display_name)
        self.assertEqual(payload['current_batter']['walkup_song_title'], "Batter Three Riff")

        # Record 3 outs and verify half-inning automatically flips to Bottom 1 and clears bases
        self.client.post(reverse('dugout_action', args=[game.id]), data={'action': 'single'}, content_type='application/json')
        game.refresh_from_db()
        self.assertTrue(game.runner_on_first)
        self.assertEqual(game.team2_hits, 1)

        for _ in range(3):
            self.client.post(reverse('dugout_action', args=[game.id]), data={'action': 'out'}, content_type='application/json')

        game.refresh_from_db()
        self.assertEqual(game.inning_half, 'bottom')
        self.assertEqual(game.current_inning, 1)
        self.assertEqual(game.outs, 0)
        self.assertFalse(game.runner_on_first)

        # Verify public GameCast & live-state endpoints
        resp_gc = self.client.get(reverse('gamecast', args=[game.id]))
        self.assertEqual(resp_gc.status_code, 200)
        resp_state = self.client.get(reverse('game_live_state', args=[game.id]))
        self.assertEqual(resp_state.status_code, 200)
        self.assertEqual(resp_state.json()['inning_half'], 'bottom')

    def test_play_outcomes_do_not_auto_advance_batter(self):
        p2 = CustomUser.objects.create_user(username="na_p2", password="password123", first_name="Two", last_name="Hitter", role="player")
        p3 = CustomUser.objects.create_user(username="na_p3", password="password123", first_name="Three", last_name="Hitter", role="player")
        self.team2.players.add(p2, p3)

        game = Game.objects.create(
            season=self.season,
            team1=self.team1,
            team2=self.team2,
            date=timezone.now(),
            location="Diamond 2",
            status='scheduled',
        )
        self.client.login(username="coach_user", password="password123")
        self.client.get(reverse('dugout_console', args=[game.id]))
        game.refresh_from_db()
        starting_batter_id = game.current_batter_id

        # Play outcomes reset count without changing current_batter or firing walk-up audio
        resp_single = self.client.post(
            reverse('dugout_action', args=[game.id]),
            data={'action': 'single'},
            content_type='application/json',
        )
        self.assertEqual(resp_single.status_code, 200)
        self.assertFalse(resp_single.json()['trigger_walkup'])
        game.refresh_from_db()
        self.assertEqual(game.current_batter_id, starting_batter_id)

        resp_out = self.client.post(
            reverse('dugout_action', args=[game.id]),
            data={'action': 'out'},
            content_type='application/json',
        )
        self.assertEqual(resp_out.status_code, 200)
        self.assertFalse(resp_out.json()['trigger_walkup'])
        game.refresh_from_db()
        self.assertEqual(game.current_batter_id, starting_batter_id)

        # Explicit next_batter advances hitter and triggers walk-up music on cue
        resp_next = self.client.post(
            reverse('dugout_action', args=[game.id]),
            data={'action': 'next_batter'},
            content_type='application/json',
        )
        self.assertEqual(resp_next.status_code, 200)
        self.assertTrue(resp_next.json()['trigger_walkup'])
        game.refresh_from_db()
        self.assertNotEqual(game.current_batter_id, starting_batter_id)

    def test_multi_out_removes_selected_runners_from_diamond(self):
        game = Game.objects.create(
            season=self.season,
            team1=self.team1,
            team2=self.team2,
            date=timezone.now(),
            location="Diamond 2",
            status='in_progress',
            outs=0,
            runner_on_first=True,
            runner_on_second=True,
            runner_on_third=False,
        )
        self.client.login(username="coach_user", password="password123")
        resp = self.client.post(
            reverse('dugout_action', args=[game.id]),
            data={'action': 'multi_out', 'out_targets': ['batter', '1B']},
            content_type='application/json',
        )
        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertFalse(payload['trigger_walkup'])
        game.refresh_from_db()
        self.assertEqual(game.outs, 2)
        self.assertFalse(game.runner_on_first)
        self.assertTrue(game.runner_on_second)
        self.assertFalse(game.runner_on_third)

    def test_runner_identity_last_out_and_courtesy_runner(self):
        from stats.models import PlayerGameStat

        p2 = CustomUser.objects.create_user(username="cr_p2", password="password123", first_name="Fast", last_name="Runner", role="player", jersey_number=21)
        p3 = CustomUser.objects.create_user(username="cr_p3", password="password123", first_name="Third", last_name="Hitter", role="player", jersey_number=33)
        self.team2.players.add(p2, p3)

        game = Game.objects.create(
            season=self.season,
            team1=self.team1,
            team2=self.team2,
            date=timezone.now(),
            location="Diamond 3",
            status='scheduled',
        )
        self.client.login(username="coach_user", password="password123")
        self.client.get(reverse('dugout_console', args=[game.id]))
        game.refresh_from_db()
        first_batter = game.current_batter
        entry_first = game.lineup_entries.get(team=self.team2, player=first_batter)

        # Designate p2 as courtesy runner for first_batter
        resp_cr = self.client.post(
            reverse('dugout_action', args=[game.id]),
            data={'action': 'set_courtesy_runner', 'entry_id': entry_first.id, 'runner_id': p2.id},
            content_type='application/json',
        )
        self.assertEqual(resp_cr.status_code, 200)

        # First batter hits a single -> runner_first set + auto courtesy prompt returned
        resp_1b = self.client.post(
            reverse('dugout_action', args=[game.id]),
            data={'action': 'single'},
            content_type='application/json',
        )
        d1 = resp_1b.json()
        self.assertEqual(d1['runners']['1B']['id'], first_batter.id)
        self.assertIsNotNone(d1['courtesy_runner_prompt'])
        self.assertEqual(d1['courtesy_runner_prompt']['base'], '1B')
        self.assertEqual(d1['courtesy_runner_prompt']['runner_id'], p2.id)

        # Swap in designated courtesy runner onto 1B
        resp_swap = self.client.post(
            reverse('dugout_action', args=[game.id]),
            data={'action': 'swap_runner', 'base': '1B', 'runner_id': p2.id},
            content_type='application/json',
        )
        self.assertEqual(resp_swap.json()['runners']['1B']['id'], p2.id)

        # Next batter (p2) doubles -> p2 advances to 3B, batter on 2B; then advance 3B home credits p2 with Runs Scored
        self.client.post(reverse('dugout_action', args=[game.id]), data={'action': 'next_batter'}, content_type='application/json')
        d2 = self.client.post(reverse('dugout_action', args=[game.id]), data={'action': 'double'}, content_type='application/json').json()
        self.assertEqual(d2['runners']['3B']['id'], p2.id)

        self.client.post(
            reverse('dugout_action', args=[game.id]),
            data={'action': 'advance_runner', 'from_base': '3B', 'to_base': 'home'},
            content_type='application/json',
        )
        runs_stat = PlayerGameStat.objects.filter(game=game, player=p2, category='Runs Scored').first()
        self.assertIsNotNone(runs_stat)
        self.assertEqual(runs_stat.value, 1)

        # Next batter records an out -> tracked as last_out for team2
        self.client.post(reverse('dugout_action', args=[game.id]), data={'action': 'next_batter'}, content_type='application/json')
        d3 = self.client.post(reverse('dugout_action', args=[game.id]), data={'action': 'out'}, content_type='application/json').json()
        game.refresh_from_db()
        self.assertEqual(game.last_out_team2_id, game.current_batter_id)
        self.assertEqual(d3['last_out']['id'], game.current_batter_id)

    def test_third_out_leaves_batter_blank_until_next_batter(self):
        home_p1 = CustomUser.objects.create_user(username="home_leadoff", password="password123", role="player")
        away_p1 = CustomUser.objects.create_user(username="away_leadoff", password="password123", role="player")
        self.team1.players.add(home_p1)
        self.team2.players.add(away_p1)
        game = Game.objects.create(
            season=self.season,
            team1=self.team1,
            team2=self.team2,
            date=timezone.now(),
            location="Diamond 4",
            status='scheduled',
        )
        self.client.login(username="coach_user", password="password123")
        self.client.get(reverse('dugout_console', args=[game.id]))
        game.refresh_from_db()
        home_leadoff = game.lineup_entries.filter(team=self.team1, is_present=True, player__isnull=False).order_by('batting_order').first().player

        # Record 2 outs, then 3rd out retires the top of the 1st
        self.client.post(reverse('dugout_action', args=[game.id]), data={'action': 'out'}, content_type='application/json')
        self.client.post(reverse('dugout_action', args=[game.id]), data={'action': 'next_batter'}, content_type='application/json')
        self.client.post(reverse('dugout_action', args=[game.id]), data={'action': 'out'}, content_type='application/json')
        self.client.post(reverse('dugout_action', args=[game.id]), data={'action': 'next_batter'}, content_type='application/json')
        resp_3rd = self.client.post(reverse('dugout_action', args=[game.id]), data={'action': 'out'}, content_type='application/json')
        self.assertEqual(resp_3rd.status_code, 200)
        d3 = resp_3rd.json()
        game.refresh_from_db()

        self.assertEqual(game.inning_half, 'bottom')
        self.assertEqual(game.outs, 0)
        self.assertIsNone(game.current_batter)
        self.assertIsNone(d3['current_batter'])
        self.assertFalse(d3['trigger_walkup'])
        self.assertEqual(d3['on_deck_batter']['id'], home_leadoff.id)

        # Pushing next_batter brings up the home leadoff hitter and triggers walk-up cue
        resp_next = self.client.post(reverse('dugout_action', args=[game.id]), data={'action': 'next_batter'}, content_type='application/json')
        self.assertEqual(resp_next.status_code, 200)
        dn = resp_next.json()
        game.refresh_from_db()
        self.assertEqual(game.current_batter_id, home_leadoff.id)
        self.assertEqual(dn['current_batter']['id'], home_leadoff.id)
        self.assertTrue(dn['trigger_walkup'])

    def test_hits_do_not_trigger_announcement_or_walkup(self):
        away_p1 = CustomUser.objects.create_user(username="hit_away_1", password="password123", role="player")
        self.team2.players.add(away_p1)
        game = Game.objects.create(
            season=self.season,
            team1=self.team1,
            team2=self.team2,
            date=timezone.now(),
            location="Diamond 5",
            status='scheduled',
        )
        self.client.login(username="coach_user", password="password123")
        self.client.get(reverse('dugout_console', args=[game.id]))

        for hit_action in ('single', 'double', 'triple'):
            resp = self.client.post(
                reverse('dugout_action', args=[game.id]),
                data={'action': hit_action},
                content_type='application/json',
            )
            self.assertEqual(resp.status_code, 200)
            data = resp.json()
            self.assertFalse(data['trigger_walkup'])

    def test_error_advances_runners_without_adding_phantom_runner(self):
        p1 = CustomUser.objects.create_user(username="err_p1", password="password123", first_name="Alex", last_name="One", role="player", jersey_number=11)
        p2 = CustomUser.objects.create_user(username="err_p2", password="password123", first_name="Blake", last_name="Two", role="player", jersey_number=22)
        self.team2.players.add(p1, p2)
        game = Game.objects.create(
            season=self.season,
            team1=self.team1,
            team2=self.team2,
            date=timezone.now(),
            location="Diamond 6",
            status='scheduled',
        )
        self.client.login(username="coach_user", password="password123")
        self.client.get(reverse('dugout_console', args=[game.id]))
        game.refresh_from_db()
        first_batter = game.current_batter

        # Batter hits a single -> occupies 1B with runner identity intact
        resp_1b = self.client.post(
            reverse('dugout_action', args=[game.id]),
            data={'action': 'single'},
            content_type='application/json',
        )
        self.assertEqual(resp_1b.status_code, 200)
        game.refresh_from_db()
        self.assertTrue(game.runner_on_first)
        self.assertEqual(game.runner_first_id, first_batter.id)

        # Error (E) advances the runner to 2B and leaves 1B empty
        resp_err = self.client.post(
            reverse('dugout_action', args=[game.id]),
            data={'action': 'reached_on_error'},
            content_type='application/json',
        )
        self.assertEqual(resp_err.status_code, 200)
        d_err = resp_err.json()
        game.refresh_from_db()
        self.assertFalse(game.runner_on_first)
        self.assertIsNone(game.runner_first)
        self.assertIsNone(d_err['runners']['1B'])
        self.assertTrue(game.runner_on_second)
        self.assertEqual(game.runner_second_id, first_batter.id)
        self.assertEqual(d_err['runners']['2B']['id'], first_batter.id)

    def test_undo_removes_latest_play_from_log(self):
        p1 = CustomUser.objects.create_user(username="undo_p1", password="password123", first_name="Casey", last_name="Bat", role="player", jersey_number=9)
        self.team2.players.add(p1)
        game = Game.objects.create(
            season=self.season,
            team1=self.team1,
            team2=self.team2,
            date=timezone.now(),
            location="Diamond 7",
            status='scheduled',
        )
        self.client.login(username="coach_user", password="password123")
        self.client.get(reverse('dugout_console', args=[game.id]))
        game.refresh_from_db()
        log_before = list(game.play_by_play or [])

        # Record an out first so play_by_play is non-empty, then a single
        self.client.post(reverse('dugout_action', args=[game.id]), data={'action': 'out'}, content_type='application/json')
        game.refresh_from_db()
        log_after_out = list(game.play_by_play or [])

        self.client.post(reverse('dugout_action', args=[game.id]), data={'action': 'single'}, content_type='application/json')
        game.refresh_from_db()
        self.assertIn('hits a single', game.play_by_play[0])

        # Undo should remove the Single entry and restore log_after_out cleanly
        resp_undo = self.client.post(reverse('dugout_action', args=[game.id]), data={'action': 'undo'}, content_type='application/json')
        self.assertEqual(resp_undo.status_code, 200)
        game.refresh_from_db()
        self.assertEqual(game.play_by_play, log_after_out)
        self.assertFalse(any('hits a single' in entry for entry in game.play_by_play))
        self.assertGreaterEqual(len(log_after_out), len(log_before))

    def test_undo_rolls_back_player_game_stat(self):
        p1 = CustomUser.objects.create_user(username="undo_stat_p1", password="password123", first_name="Stat", last_name="One", role="player", jersey_number=15)
        self.team2.players.add(p1)
        game = Game.objects.create(
            season=self.season,
            team1=self.team1,
            team2=self.team2,
            date=timezone.now(),
            location="Diamond 8",
            status='scheduled',
        )
        self.client.login(username="coach_user", password="password123")
        self.client.get(reverse('dugout_console', args=[game.id]))
        game.refresh_from_db()
        batter = game.current_batter

        self.client.post(reverse('dugout_action', args=[game.id]), data={'action': 'single'}, content_type='application/json')
        stat = PlayerGameStat.objects.get(game=game, player=batter, category='Hits')
        self.assertEqual(stat.value, 1)

        self.client.post(reverse('dugout_action', args=[game.id]), data={'action': 'undo'}, content_type='application/json')
        stat.refresh_from_db()
        self.assertEqual(stat.value, 0)

    def test_advance_runner_cascades_occupied_lead_runners(self):
        r1 = CustomUser.objects.create_user(username="casc_r1", password="password123", first_name="First", last_name="Base", role="player", jersey_number=1)
        r2 = CustomUser.objects.create_user(username="casc_r2", password="password123", first_name="Second", last_name="Base", role="player", jersey_number=2)
        self.team2.players.add(r1, r2)
        game = Game.objects.create(
            season=self.season,
            team1=self.team1,
            team2=self.team2,
            date=timezone.now(),
            location="Diamond 9",
            status='in_progress',
            runner_on_first=True,
            runner_first=r1,
            runner_on_second=True,
            runner_second=r2,
        )
        self.client.login(username="coach_user", password="password123")

        # 1B -> 3B with 2B occupied: r2 scores at home, r1 takes 3B, 2B clears
        resp = self.client.post(
            reverse('dugout_action', args=[game.id]),
            data={'action': 'advance_runner', 'from_base': '1B', 'to_base': '3B'},
            content_type='application/json',
        )
        self.assertEqual(resp.status_code, 200)
        game.refresh_from_db()
        self.assertFalse(game.runner_on_first)
        self.assertFalse(game.runner_on_second)
        self.assertTrue(game.runner_on_third)
        self.assertEqual(game.runner_third_id, r1.id)
        self.assertEqual(game.team2_score, 1)
        self.assertEqual(PlayerGameStat.objects.get(game=game, player=r2, category='Runs Scored').value, 1)

    def test_home_run_limit_and_inside_the_park_exemption(self):
        self.league.sport = 'softball'
        self.league.home_run_limit_per_game = 1
        self.league.save()

        p1 = CustomUser.objects.create_user(username="hr_p1", password="password123", first_name="Power", last_name="Hitter", role="player", jersey_number=44)
        self.team2.players.add(p1)
        game = Game.objects.create(
            season=self.season,
            team1=self.team1,
            team2=self.team2,
            date=timezone.now(),
            location="Diamond 10",
            status='scheduled',
        )
        self.client.login(username="coach_user", password="password123")
        self.client.get(reverse('dugout_console', args=[game.id]))

        # 1st over-the-fence HR counts normally
        d1 = self.client.post(
            reverse('dugout_action', args=[game.id]),
            data={'action': 'homerun', 'inside_the_park': False},
            content_type='application/json',
        ).json()
        self.assertEqual(d1['team2_score'], 1)
        self.assertEqual(d1['team2_over_fence_hrs'], 1)
        self.assertEqual(d1['outs'], 0)

        # 2nd over-the-fence HR exceeds limit -> automatic out!
        self.client.post(reverse('dugout_action', args=[game.id]), data={'action': 'next_batter'}, content_type='application/json')
        d2 = self.client.post(
            reverse('dugout_action', args=[game.id]),
            data={'action': 'homerun', 'inside_the_park': False},
            content_type='application/json',
        ).json()
        self.assertEqual(d2['team2_score'], 1)
        self.assertEqual(d2['outs'], 1)

        # Inside-the-park HR is exempt from limit and still scores
        self.client.post(reverse('dugout_action', args=[game.id]), data={'action': 'next_batter'}, content_type='application/json')
        d3 = self.client.post(
            reverse('dugout_action', args=[game.id]),
            data={'action': 'homerun', 'inside_the_park': True},
            content_type='application/json',
        ).json()
        self.assertEqual(d3['team2_score'], 2)
        self.assertEqual(d3['team2_over_fence_hrs'], 1)

    def test_walk_off_alert_bottom_seventh_and_later(self):
        self.league.sport = 'softball'
        self.league.save()
        home_p = CustomUser.objects.create_user(username="wo_home", password="password123", role="player", jersey_number=7)
        self.team1.players.add(home_p)
        game = Game.objects.create(
            season=self.season,
            team1=self.team1,
            team2=self.team2,
            date=timezone.now(),
            location="Diamond 11",
            status='in_progress',
            current_inning=7,
            inning_half='bottom',
            team1_score=3,
            team2_score=3,
            runner_on_third=True,
            current_batter=home_p,
        )
        self.client.login(username="coach_user", password="password123")
        d = self.client.post(
            reverse('dugout_action', args=[game.id]),
            data={'action': 'single'},
            content_type='application/json',
        ).json()
        self.assertTrue(d['walk_off_alert']['triggered'])
        self.assertEqual(d['team1_score'], 4)

    def test_walk_off_mercy_rule_home_team_bottom_inning(self):
        self.league.sport = 'softball'
        self.league.mercy_rule_tier3_runs = 10
        self.league.mercy_rule_tier3_inning = 5
        self.league.inning_run_limit = None
        self.league.save()

        home_p = CustomUser.objects.create_user(username="wo_mercy_home", password="password123", role="player", jersey_number=19)
        self.team1.players.add(home_p)
        game = Game.objects.create(
            season=self.season,
            team1=self.team1,
            team2=self.team2,
            date=timezone.now(),
            location="Diamond 12",
            status='in_progress',
            current_inning=5,
            inning_half='bottom',
            team1_score=11,
            team2_score=2,
            runner_on_third=True,
            current_batter=home_p,
        )
        self.client.login(username="coach_user", password="password123")
        d = self.client.post(
            reverse('dugout_action', args=[game.id]),
            data={'action': 'single'},
            content_type='application/json',
        ).json()
        self.assertEqual(d['team1_score'], 12)
        self.assertTrue(d['mercy_rule_alert']['triggered'])
        self.assertTrue(d['walk_off_alert']['triggered'])
        self.assertIn('Walk-Off Mercy Rule Win', d['walk_off_alert']['message'])

    def test_gamecast_and_live_state_include_player_stats_and_count(self):
        p1 = CustomUser.objects.create_user(username="gc_p1", password="password123", first_name="Sam", last_name="Spectator", role="player", jersey_number=12)
        self.team2.players.add(p1)
        game = Game.objects.create(
            season=self.season,
            team1=self.team1,
            team2=self.team2,
            date=timezone.now(),
            location="Diamond 13",
            status='scheduled',
        )
        self.client.login(username="coach_user", password="password123")
        self.client.get(reverse('dugout_console', args=[game.id]))
        game.refresh_from_db()
        batter = game.current_batter

        self.client.post(reverse('dugout_action', args=[game.id]), data={'action': 'count_ball'}, content_type='application/json')
        self.client.post(reverse('dugout_action', args=[game.id]), data={'action': 'single'}, content_type='application/json')

        # Public GameCast and live-state endpoint should work logged out
        self.client.logout()
        resp_gc = self.client.get(reverse('gamecast', args=[game.id]))
        self.assertEqual(resp_gc.status_code, 200)
        self.assertContains(resp_gc, 'gcRosterDrawer')
        self.assertContains(resp_gc, 'gc-play-toggle-btn')

        resp_live = self.client.get(reverse('game_live_state', args=[game.id]))
        self.assertEqual(resp_live.status_code, 200)
        payload = resp_live.json()
        self.assertEqual(payload['runners']['1B']['id'], batter.id)
        self.assertEqual(payload['player_stats'][str(batter.id)]['H'], 1)

    def test_game_detail_hides_rsvp_and_walkup_for_anonymous_users(self):
        present_p = CustomUser.objects.create_user(
            username="gd_present", password="password123", first_name="Here", last_name="Player",
            role="player", jersey_number=10, walkup_song_title="Secret Walkup Jam",
        )
        absent_p = CustomUser.objects.create_user(
            username="gd_absent", password="password123", first_name="Missing", last_name="Bench",
            role="player", jersey_number=99,
        )
        self.team1.players.add(present_p, absent_p)
        game = Game.objects.create(
            season=self.season,
            team1=self.team1,
            team2=self.team2,
            date=timezone.now(),
            location="Diamond 14",
            status='in_progress',
        )
        GameLineupEntry.objects.create(game=game, team=self.team1, player=present_p, batting_order=1, is_present=True)
        GameLineupEntry.objects.create(game=game, team=self.team1, player=absent_p, batting_order=2, is_present=False)
        PlayerGameStat.objects.create(game=game, player=present_p, team=self.team1, category='Hits', value=2)

        self.client.logout()
        resp = self.client.get(reverse('game_detail', args=[game.id]))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Here Player')
        self.assertNotContains(resp, 'Missing Bench')
        self.assertNotContains(resp, 'Confirmed In')
        self.assertNotContains(resp, 'Secret Walkup Jam')
        self.assertContains(resp, 'boxScoreStatTabs')

    def test_basketball_game_uses_sport_aware_console_and_gamecast_labels(self):
        self.league.sport = 'basketball'
        self.league.save()
        game = Game.objects.create(
            season=self.season,
            team1=self.team1,
            team2=self.team2,
            date=timezone.now(),
            location="Main Gym",
            status='in_progress',
        )
        self.client.login(username="coach_user", password="password123")

        resp_detail = self.client.get(reverse('game_detail', args=[game.id]))
        self.assertEqual(resp_detail.status_code, 200)
        self.assertContains(resp_detail, 'Open Court Console')
        self.assertNotContains(resp_detail, 'Open Dugout Console')

        resp_console = self.client.get(reverse('dugout_console', args=[game.id]))
        self.assertEqual(resp_console.status_code, 200)
        self.assertContains(resp_console, 'POINTS')

        resp_gc = self.client.get(reverse('gamecast', args=[game.id]))
        self.assertEqual(resp_gc.status_code, 200)
        self.assertContains(resp_gc, 'Court Console')
        self.assertContains(resp_gc, 'Points')

    def test_basketball_advance_quarter_halftime_foul_reset_and_possession(self):
        self.league.sport = 'basketball'
        self.league.save()
        self.assertEqual(self.league.period_label, 'Quarter')

        game = Game.objects.create(
            season=self.season,
            team1=self.team1,
            team2=self.team2,
            date=timezone.now(),
            location="Main Gym",
            status='in_progress',
            current_inning=1,
            team1_fouls=7,
            team2_fouls=4,
        )
        self.client.login(username="coach_user", password="password123")
        url = reverse('dugout_action', args=[game.id])

        # Possession toggle flips away <-> home
        d_poss = self.client.post(url, data={'action': 'toggle_possession'}, content_type='application/json').json()
        self.assertEqual(d_poss['possession_side'], 'home')
        self.assertTrue(d_poss['play_by_play'][0].startswith('[Q1]'))
        d_poss2 = self.client.post(url, data={'action': 'toggle_possession'}, content_type='application/json').json()
        self.assertEqual(d_poss2['possession_side'], 'away')

        # Q1 -> Q2 keeps fouls (team1 has 7 fouls -> team2 has bonus)
        d_q2 = self.client.post(url, data={'action': 'advance_period'}, content_type='application/json').json()
        self.assertEqual(d_q2['current_inning'], 2)
        self.assertTrue(d_q2['play_by_play'][0].startswith('[Q2]'))
        self.assertEqual(d_q2['team1_fouls'], 7)
        self.assertTrue(d_q2['team2_bonus'])
        self.assertFalse(d_q2['team1_bonus'])

        # Q2 -> Q3 (Halftime) resets team fouls
        d_q3 = self.client.post(url, data={'action': 'advance_period'}, content_type='application/json').json()
        self.assertEqual(d_q3['current_inning'], 3)
        self.assertTrue(d_q3['play_by_play'][0].startswith('[Q3]'))
        self.assertEqual(d_q3['team1_fouls'], 0)
        self.assertEqual(d_q3['team2_fouls'], 0)

        # Q3 -> Q4 -> OT (inning 5)
        self.client.post(url, data={'action': 'advance_period'}, content_type='application/json')
        d_ot = self.client.post(url, data={'action': 'advance_period'}, content_type='application/json').json()
        self.assertEqual(d_ot['current_inning'], 5)
        self.assertTrue(d_ot['play_by_play'][0].startswith('[OT 1]'))
        self.assertIn('OT 1', d_ot['play_by_play'][0])
        self.assertFalse(any(entry.startswith('[Top') or entry.startswith('[Bot') for entry in d_ot['play_by_play']))


    def test_pwa_manifest_and_offline_batch_sync(self):
        # 1. PWA ServiceWorker route check
        resp_sw = self.client.get('/sw.js')
        self.assertEqual(resp_sw.status_code, 200)
        self.assertIn('csl-dugout-v1', resp_sw.content.decode('utf-8'))

        # 2. Public No-Login Browsing Verification
        self.client.logout()
        resp_public_season = self.client.get(reverse('season_detail', args=[self.season.id]))
        self.assertEqual(resp_public_season.status_code, 200)
        self.assertContains(resp_public_season, "Teams &amp; Standings")

        resp_public_leagues = self.client.get(reverse('league_list'))
        self.assertEqual(resp_public_leagues.status_code, 200)

        # 3. Batch Sync Endpoint test
        game = Game.objects.create(
            season=self.season,
            team1=self.team1,
            team2=self.team2,
            date=timezone.now(),
            location="Diamond 2",
            status='scheduled',
        )
        self.team2.players.add(self.player_user)
        self.client.login(username="coach_user", password="password123")

        # Simulate offline actions queued by mobile browser: single, run_plus, out
        queued_actions = [
            {'action': 'single', 'extra': {}},
            {'action': 'run_plus', 'team': 'team2'},
            {'action': 'out', 'extra': {}},
        ]
        resp_sync = self.client.post(
            reverse('dugout_batch_sync', args=[game.id]),
            data={'actions': queued_actions},
            content_type='application/json',
        )
        self.assertEqual(resp_sync.status_code, 200)
        payload = resp_sync.json()
        self.assertEqual(payload['synced_count'], 3)
        self.assertEqual(payload['team2_score'], 1)
        self.assertEqual(payload['team2_hits'], 1)
        self.assertEqual(payload['outs'], 1)

        game.refresh_from_db()
        self.assertEqual(game.team2_score, 1)
        self.assertEqual(game.team2_hits, 1)
        self.assertEqual(game.outs, 1)


    def test_practice_sandbox_requires_login(self):
        # 1. Unregistered guest redirected to login
        resp_guest = self.client.get(reverse('practice_sandbox'))
        self.assertEqual(resp_guest.status_code, 302)
        self.assertIn(reverse('login'), resp_guest.url)

        # 2. Logged in volunteer has access
        self.client.login(username="coach_user", password="password123")
        resp_member = self.client.get(reverse('practice_sandbox'))
        self.assertEqual(resp_member.status_code, 200)



    def test_dugout_live_in_game_substitution(self):
        player_sub = CustomUser.objects.create_user(
            username="sub_player",
            email="sub@gracefellowship.org",
            first_name="Marcus",
            last_name="Sub",
            jersey_number=99,
            church=self.church
        )
        self.team1.players.add(self.coach_user, player_sub)

        game = Game.objects.create(
            season=self.season,
            team1=self.team1,
            team2=self.team2,
            date=timezone.now(),
            location="Diamond #2",
            status="in_progress",
            current_inning=2
        )
        game.ensure_lineups_initialized()

        e_coach = game.lineup_entries.get(team=self.team1, player=self.coach_user)
        e_coach.batting_order = 1
        e_coach.field_position = "Shortstop"
        e_coach.is_present = True
        e_coach.save()

        e_sub = game.lineup_entries.get(team=self.team1, player=player_sub)
        e_sub.batting_order = 2
        e_sub.field_position = "Bench"
        e_sub.is_present = False
        e_sub.save()

        game.current_batter = self.coach_user
        game.save()

        # Coach substitutes Marcus in for Coach
        self.client.login(username="coach_user", password="password123")
        resp = self.client.post(reverse('dugout_action', args=[game.id]), json.dumps({
            'action': 'substitute_player',
            'out_entry_id': e_coach.id,
            'in_entry_id': e_sub.id,
        }), content_type='application/json')
        self.assertEqual(resp.status_code, 200)

        e_coach.refresh_from_db()
        e_sub.refresh_from_db()
        game.refresh_from_db()

        self.assertFalse(e_coach.is_present)
        self.assertTrue(e_sub.is_present)
        self.assertEqual(e_sub.batting_order, 1)
        self.assertEqual(e_sub.field_position, "Shortstop")
        self.assertEqual(game.current_batter, player_sub)



    def test_dugout_active_scorer_lock_and_takeover(self):
        # Setup: Coach 1 (team1 captain) and Coach 2 (team2 captain)
        coach2 = CustomUser.objects.create_user(
            username="coach2_user", password="password123", role="coach", church=self.church
        )
        self.team2.captain = coach2
        self.team2.save()

        game = Game.objects.create(
            season=self.season, team1=self.team1, team2=self.team2,
            date=timezone.now(), location="Diamond 1", status='scheduled'
        )

        # 1. Coach 1 opens console -> acquires lock
        self.client.login(username="coach_user", password="password123")
        resp = self.client.get(reverse('dugout_console', args=[game.id]))
        self.assertEqual(resp.status_code, 200)
        game.refresh_from_db()
        self.assertEqual(game.active_scorer, self.coach_user)

        # 2. Coach 2 attempts an action -> HTTP 423 Locked
        self.client.login(username="coach2_user", password="password123")
        action_resp = self.client.post(
            reverse('dugout_action', args=[game.id]),
            data=json.dumps({'action': 'run_plus', 'team': 'team2'}),
            content_type='application/json'
        )
        self.assertEqual(action_resp.status_code, 423)
        self.assertTrue(action_resp.json().get('locked'))
        self.assertIn("currently active", action_resp.json().get('error'))

        # 3. Coach 2 takes over scoring
        takeover_resp = self.client.post(
            reverse('take_over_dugout_scoring', args=[game.id]),
            content_type='application/json'
        )
        self.assertEqual(takeover_resp.status_code, 200)
        game.refresh_from_db()
        self.assertEqual(game.active_scorer, coach2)

        # 4. Now Coach 2 can successfully score
        action_resp2 = self.client.post(
            reverse('dugout_action', args=[game.id]),
            data=json.dumps({'action': 'run_plus', 'team': 'team2', 'points': 1}),
            content_type='application/json'
        )
        self.assertEqual(action_resp2.status_code, 200)
        game.refresh_from_db()
        self.assertEqual(game.team2_score, 1)



    def test_official_referee_score_submission_bypasses_confirmation(self):
        # Certified referee assigned in Officials Hub
        referee = CustomUser.objects.create_user(
            username="referee_bob", password="password123", role="referee", church=self.church
        )
        self.season.officials_pool.add(referee)

        game = Game.objects.create(
            season=self.season, team1=self.team1, team2=self.team2,
            date=timezone.now(), location="Court 1", status='scheduled'
        )
        from leagues.models import GameOfficialAssignment
        GameOfficialAssignment.objects.create(
            game=game, official=referee, role='head_ref', status='confirmed'
        )

        # Referee submits score
        self.client.login(username="referee_bob", password="password123")
        post_data = {
            'team1_score': 55,
            'team2_score': 48,
            'status': 'completed',
            'notes': 'Clean game officiated by Bob.'
        }
        resp = self.client.post(reverse('record_game_score', args=[game.id]), post_data)
        self.assertEqual(resp.status_code, 302)

        game.refresh_from_db()
        # Authoritative: immediately completed and confirmed
        self.assertEqual(game.status, 'completed')
        self.assertTrue(game.score_confirmed)
        self.assertEqual(game.score_submitted_by, referee)

        # Standings immediately count the win
        standings = self.season.get_standings()
        eagles_standing = next(s for s in standings if s['team'] == self.team1)
        self.assertEqual(eagles_standing['wins'], 1)

        # Coach cannot overwrite referee score
        self.client.login(username="coach_user", password="password123")
        overwrite_resp = self.client.post(reverse('record_game_score', args=[game.id]), {
            'team1_score': 60,
            'team2_score': 48,
            'status': 'completed'
        })
        self.assertEqual(overwrite_resp.status_code, 302)
        game.refresh_from_db()
        self.assertEqual(game.team1_score, 55)  # Unchanged!



    def test_coach_score_submission_pending_confirmation_and_opponent_confirm(self):
        coach2 = CustomUser.objects.create_user(
            username="coach2_user", password="password123", role="coach", church=self.church
        )
        self.team2.captain = coach2
        self.team2.save()

        game = Game.objects.create(
            season=self.season, team1=self.team1, team2=self.team2,
            date=timezone.now(), location="Field A", status='scheduled'
        )

        # Coach 1 reports score
        self.client.login(username="coach_user", password="password123")
        resp = self.client.post(reverse('record_game_score', args=[game.id]), {
            'team1_score': 7,
            'team2_score': 4,
            'status': 'completed'
        })
        self.assertEqual(resp.status_code, 302)

        game.refresh_from_db()
        # Streamlined verification: coach score immediately completes the game & updates standings
        self.assertEqual(game.status, 'completed')
        self.assertTrue(game.score_confirmed)
        self.assertEqual(game.score_submitted_by, self.coach_user)

        standings = self.season.get_standings()
        eagles_standing = next(s for s in standings if s['team'] == self.team1)
        self.assertEqual(eagles_standing['wins'], 1)

        # Opposing Coach 2 can dispute the completed game via Dispute modal
        self.client.login(username="coach2_user", password="password123")
        disp_resp = self.client.post(reverse('dispute_game_score', args=[game.id]), {
            'dispute_category': 'score',
            'dispute_notes': 'Checking final scorebook discrepancy',
            'team1_score': 6,
            'team2_score': 7,
        })
        self.assertEqual(disp_resp.status_code, 302)
        game.refresh_from_db()
        self.assertEqual(game.status, 'disputed')

        # Commissioner resolves and finalizes official score
        self.client.login(username="admin_user", password="password123")
        confirm_resp = self.client.post(reverse('confirm_game_score', args=[game.id]))
        self.assertEqual(confirm_resp.status_code, 302)

        game.refresh_from_db()
        self.assertEqual(game.status, 'completed')
        self.assertTrue(game.score_confirmed)
        self.assertEqual(game.score_confirmed_by, self.admin_user)

        # Standings continue to reflect verified result
        standings_after = self.season.get_standings()
        eagles_after = next(s for s in standings_after if s['team'] == self.team1)
        self.assertEqual(eagles_after['wins'], 1)



    def test_coach_score_dispute_and_commissioner_resolution(self):
        coach2 = CustomUser.objects.create_user(
            username="coach2_user", password="password123", role="coach", church=self.church
        )
        self.team2.captain = coach2
        self.team2.save()

        game = Game.objects.create(
            season=self.season, team1=self.team1, team2=self.team2,
            date=timezone.now(), location="Field A", status='scheduled'
        )

        # Coach 1 submits score 12 - 3
        self.client.login(username="coach_user", password="password123")
        self.client.post(reverse('record_game_score', args=[game.id]), {
            'team1_score': 12,
            'team2_score': 3,
            'status': 'completed'
        })
        game.refresh_from_db()
        self.assertEqual(game.status, 'completed')

        # Coach 2 disputes the completed game score
        self.client.login(username="coach2_user", password="password123")
        disp_resp = self.client.post(reverse('dispute_game_score', args=[game.id]), {
            'dispute_category': 'score',
            'dispute_notes': "Runs in 6th inning were not counted in opposing book. Correct score is 9-7.",
            'team1_score': 9,
            'team2_score': 7
        })
        self.assertEqual(disp_resp.status_code, 302)

        game.refresh_from_db()
        self.assertEqual(game.status, 'disputed')
        self.assertEqual(game.dispute_category, 'score')
        self.assertIn("Runs in 6th inning were not counted", game.score_dispute_notes)

        # Commissioner command center shows disputed scores count
        self.client.login(username="admin_user", password="password123")
        commish_home = self.client.get(reverse('home'))
        self.assertContains(commish_home, "Disputed Scores")

        # Coach 2 cannot resolve the dispute (commissioner only)
        self.client.login(username="coach2_user", password="password123")
        unauth_resolve = self.client.post(reverse('resolve_score_dispute', args=[game.id]), {
            'team1_score': 9, 'team2_score': 7, 'resolution_notes': "Coach self resolution"
        })
        self.assertEqual(unauth_resolve.status_code, 302)
        game.refresh_from_db()
        self.assertEqual(game.status, 'disputed')

        # Commissioner resolves the dispute
        self.client.login(username="admin_user", password="password123")
        resolve_resp = self.client.post(reverse('resolve_score_dispute', args=[game.id]), {
            'team1_score': 10,
            'team2_score': 7,
            'resolution_notes': "Verified both scorebooks; 1 run ruled unearned in 6th."
        })
        self.assertEqual(resolve_resp.status_code, 302)

        game.refresh_from_db()
        self.assertEqual(game.status, 'completed')
        self.assertTrue(game.score_confirmed)
        self.assertEqual(game.team1_score, 10)
        self.assertEqual(game.team2_score, 7)
        self.assertEqual(game.score_confirmed_by, self.admin_user)
        self.assertIn("RESOLVED by", game.score_dispute_notes)



    def test_least_privilege_score_confirmation(self):
        unauth = CustomUser.objects.create_user(
            username="unauth_fan", password="password123", role="player"
        )
        game = Game.objects.create(
            season=self.season, team1=self.team1, team2=self.team2,
            date=timezone.now(), location="Field A", status='pending_confirmation',
            team1_score=5, team2_score=2, score_submitted_by=self.coach_user
        )

        self.client.login(username="unauth_fan", password="password123")
        # Unaffiliated player cannot confirm or dispute
        c_resp = self.client.post(reverse('confirm_game_score', args=[game.id]))
        self.assertEqual(c_resp.status_code, 302)
        game.refresh_from_db()
        self.assertFalse(game.score_confirmed)

        d_resp = self.client.post(reverse('dispute_game_score', args=[game.id]), {'dispute_notes': 'Spam'})
        self.assertEqual(d_resp.status_code, 302)
        game.refresh_from_db()
        self.assertEqual(game.status, 'pending_confirmation')



    def test_auto_finalize_stale_scores(self):
        # Game pending confirmation with score submitted 50 hours ago
        stale_game = Game.objects.create(
            season=self.season, team1=self.team1, team2=self.team2,
            date=timezone.now() - timedelta(days=3), location="Field A",
            status='pending_confirmation', team1_score=6, team2_score=4,
            score_submitted_by=self.coach_user,
            score_submitted_at=timezone.now() - timedelta(hours=50)
        )
        self.assertFalse(stale_game.score_confirmed)

        finalized_count = Game.auto_finalize_stale_pending_games(hours=48)
        self.assertGreaterEqual(finalized_count, 1)

        stale_game.refresh_from_db()
        self.assertEqual(stale_game.status, 'completed')
        self.assertTrue(stale_game.score_confirmed)
        self.assertIn("auto-confirmed", stale_game.score_audit_log[-1]['details'].lower())



    def test_bulk_confirm_pending_scores(self):
        g1 = Game.objects.create(
            season=self.season, team1=self.team1, team2=self.team2,
            date=timezone.now(), location="Field A", status='pending_confirmation',
            team1_score=5, team2_score=2, score_submitted_by=self.coach_user
        )
        g2 = Game.objects.create(
            season=self.season, team1=self.team2, team2=self.team1,
            date=timezone.now(), location="Field B", status='pending_confirmation',
            team1_score=11, team2_score=8, score_submitted_by=self.coach_user
        )

        self.client.login(username="admin_user", password="password123")
        resp = self.client.post(reverse('bulk_confirm_pending_scores'))
        self.assertEqual(resp.status_code, 302)

        g1.refresh_from_db()
        g2.refresh_from_db()
        self.assertEqual(g1.status, 'completed')
        self.assertTrue(g1.score_confirmed)
        self.assertEqual(g2.status, 'completed')
        self.assertTrue(g2.score_confirmed)



    def test_dugout_batch_sync_rejects_completed_game(self):
        game = Game.objects.create(
            season=self.season, team1=self.team1, team2=self.team2,
            date=timezone.now(), location="Field A", status='completed',
            team1_score=8, team2_score=5, score_confirmed=True
        )

        self.client.login(username="coach_user", password="password123")
        sync_payload = {
            'actions': [{'action': 'run_plus', 'team': 'team1', 'points': 5}]
        }
        resp = self.client.post(
            reverse('dugout_batch_sync', args=[game.id]),
            data=json.dumps(sync_payload),
            content_type='application/json'
        )
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(resp.json().get('status'), 'already_finalized')

        game.refresh_from_db()
        self.assertEqual(game.team1_score, 8)  # Score preserved!



    def test_forfeit_recording(self):
        game = Game.objects.create(
            season=self.season, team1=self.team1, team2=self.team2,
            date=timezone.now(), location="Field A", status='scheduled'
        )

        self.client.login(username="coach_user", password="password123")
        resp = self.client.post(reverse('record_game_forfeit', args=[game.id]), {
            'forfeiting_team_id': self.team1.id
        })
        self.assertEqual(resp.status_code, 302)

        game.refresh_from_db()
        self.assertEqual(game.status, 'completed')
        self.assertTrue(game.score_confirmed)
        self.assertEqual(game.winner, self.team2)
        self.assertEqual(game.team1_score, 0)
        self.assertGreater(game.team2_score, 0)
        self.assertIn("Forfeit recorded", game.score_audit_log[-1]['details'])



    def test_scorekeeper_undo_stack(self):
        """Verifies the 10-state undo stack correctly rolls back plays, runners, and scores."""
        self.client.force_login(self.admin_user)
        g = Game.objects.create(
            season=self.season,
            team1=self.team1,
            team2=self.team2,
            date=timezone.now(),
            location="Field A",
            status="in_progress",
            current_inning=1,
            inning_half="top",
            outs=0,
            team1_score=0,
            team2_score=0
        )
        g.ensure_lineups_initialized()
        url = reverse('dugout_action', args=[g.id])

        # 1. Action: Single (Hit + runner on 1B)
        resp = self.client.post(url, json.dumps({'action': 'single'}), content_type='application/json')
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data['runner_on_first'])
        self.assertTrue(data['can_undo'])

        # 2. Action: Home run (Score +2, runners cleared)
        resp = self.client.post(url, json.dumps({'action': 'homerun'}), content_type='application/json')
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data['team2_score'], 2)
        self.assertFalse(data['runner_on_first'])

        # 3. Action: Out (+1 out)
        resp = self.client.post(url, json.dumps({'action': 'out'}), content_type='application/json')
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data['outs'], 1)

        # 4. UNDO 1: Reverts Out (outs back to 0, score remains 2)
        resp = self.client.post(url, json.dumps({'action': 'undo'}), content_type='application/json')
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data['outs'], 0)
        self.assertEqual(data['team2_score'], 2)

        # 5. UNDO 2: Reverts Home Run (score back to 0, runner on 1B restored!)
        resp = self.client.post(url, json.dumps({'action': 'undo'}), content_type='application/json')
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data['team2_score'], 0)
        self.assertTrue(data['runner_on_first'])

        # 6. UNDO 3: Reverts Single (runner on 1B cleared, back to clean inning!)
        resp = self.client.post(url, json.dumps({'action': 'undo'}), content_type='application/json')
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertFalse(data['runner_on_first'])
        self.assertEqual(data['team2_hits'], 0)


    def test_diamond_expanded_actions_and_runner_advancement(self):
        """Verifies 2B, 3B, Sac Fly, Fielder's Choice, Errors, Base Runner movement, and Multi-Out plays."""
        self.client.force_login(self.admin_user)
        self.league.sport = 'softball'
        self.league.save()
        g = Game.objects.create(
            season=self.season,
            team1=self.team1,
            team2=self.team2,
            date=timezone.now(),
            location="Diamond #1",
            status="in_progress",
            current_inning=1,
            inning_half="top"
        )
        g.ensure_lineups_initialized()
        url = reverse('dugout_action', args=[g.id])

        # 1. Double (2B): Batter on 2B
        resp = self.client.post(url, json.dumps({'action': 'double'}), content_type='application/json')
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data['runner_on_second'])
        self.assertEqual(data['team2_hits'], 1)

        # 2. Advance Runner: Move runner from 2B to 3B
        resp = self.client.post(url, json.dumps({'action': 'advance_runner', 'from_base': '2B', 'to_base': '3B'}), content_type='application/json')
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertFalse(data['runner_on_second'])
        self.assertTrue(data['runner_on_third'])

        # 3. Sacrifice Fly: Out recorded, runner from 3B scores (+1 run)
        resp = self.client.post(url, json.dumps({'action': 'sacrifice_fly'}), content_type='application/json')
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data['outs'], 1)
        self.assertEqual(data['team2_score'], 1)
        self.assertFalse(data['runner_on_third'])

        # 4. Reached on Error (E): Safe at 1B, but NO official hit credited!
        resp = self.client.post(url, json.dumps({'action': 'reached_on_error'}), content_type='application/json')
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data['runner_on_first'])
        self.assertEqual(data['team2_hits'], 1)  # Hits did NOT increase!

        # 5. Fielder's Choice (FC): Lead runner out, batter safe at 1B
        resp = self.client.post(url, json.dumps({'action': 'fielders_choice'}), content_type='application/json')
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data['outs'], 2)
        self.assertTrue(data['runner_on_first'])

        # 6. Strikeout: Looking (ꓘ) records 3rd out -> auto switches half inning!
        resp = self.client.post(url, json.dumps({'action': 'strikeout', 'style': 'looking'}), content_type='application/json')
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data['outs'], 0)  # Reset for bottom
        self.assertEqual(data['inning_half'], 'bottom')


    def test_inning_run_limit_and_mercy_rules(self):
        """Verifies 5-run max inning enforcement and tiered mercy rule triggering."""
        self.client.force_login(self.admin_user)
        self.league.sport = 'softball'
        self.league.inning_run_limit = 5
        self.league.mercy_rule_tier1_runs = 20
        self.league.mercy_rule_tier1_inning = 3
        self.league.save()

        g = Game.objects.create(
            season=self.season,
            team1=self.team1,
            team2=self.team2,
            date=timezone.now(),
            location="Diamond #2",
            status="in_progress",
            current_inning=1,
            inning_half="top",
            current_half_runs=0
        )
        g.ensure_lineups_initialized()
        url = reverse('dugout_action', args=[g.id])

        # Score 4 runs
        self.client.post(url, json.dumps({'action': 'run_plus', 'team': 'team2', 'points': 4}), content_type='application/json')
        g.refresh_from_db()
        self.assertEqual(g.current_half_runs, 4)
        self.assertEqual(g.inning_half, 'top')

        # Score 1 more run -> 5-run limit reached! Auto-retires side and switches to bottom!
        resp = self.client.post(url, json.dumps({'action': 'run_plus', 'team': 'team2', 'points': 1}), content_type='application/json')
        data = resp.json()
        self.assertEqual(data['inning_half'], 'bottom')
        self.assertEqual(data['current_half_runs'], 0)

        # Test Mercy Rule: Lead of 21 runs after 3 innings
        g.current_inning = 3
        g.team2_score = 25
        g.team1_score = 4
        g.save()
        mercy = g.check_mercy_rule()
        self.assertTrue(mercy['triggered'])
        self.assertEqual(mercy['diff'], 21)

        # Playoff game: when enforce_mercy_rule_in_playoffs is False, mercy is bypassed
        g.game_type = 'playoff_final'
        g.save()
        self.league.enforce_mercy_rule_in_playoffs = False
        self.league.save()
        g.season.league = self.league
        mercy_playoffs = g.check_mercy_rule()
        self.assertFalse(mercy_playoffs['triggered'])

    def test_edit_league_saves_run_limit_and_tiered_mercy_rules(self):
        """Verifies LeagueUpdateView exposes and persists inning_run_limit and 3-tier mercy rules."""
        self.client.force_login(self.admin_user)
        edit_url = reverse('edit_league', args=[self.league.id])

        resp_get = self.client.get(edit_url)
        self.assertEqual(resp_get.status_code, 200)
        self.assertContains(resp_get, 'name="inning_run_limit"')
        self.assertContains(resp_get, 'name="mercy_rule_tier1_runs"')
        self.assertContains(resp_get, 'name="mercy_rule_tier2_runs"')
        self.assertContains(resp_get, 'name="mercy_rule_tier3_runs"')

        resp_post = self.client.post(edit_url, {
            'name': self.league.name,
            'sport': 'softball',
            'gender_division': 'coed',
            'min_players_to_play': '8',
            'admin': str(self.admin_user.id),
            'description': self.league.description or 'Church softball',
            'rules': 'Standard rules',
            'inning_run_limit': '6',
            'unlimited_runs_final_inning': 'on',
            'mercy_rule_tier1_runs': '20',
            'mercy_rule_tier1_inning': '3',
            'mercy_rule_tier2_runs': '15',
            'mercy_rule_tier2_inning': '4',
            'mercy_rule_tier3_runs': '10',
            'mercy_rule_tier3_inning': '5',
            'game_time_limit_minutes': '60',
            'no_new_inning_minutes': '55',
            'softball_count_1_1_start': 'on',
            'allow_courtesy_foul': 'on',
        })
        self.assertEqual(resp_post.status_code, 302)
        self.league.refresh_from_db()
        self.assertEqual(self.league.inning_run_limit, 6)
        self.assertEqual(self.league.mercy_rule_tier1_runs, 20)
        self.assertEqual(self.league.mercy_rule_tier1_inning, 3)
        self.assertEqual(self.league.mercy_rule_tier2_runs, 15)
        self.assertEqual(self.league.mercy_rule_tier2_inning, 4)
        self.assertEqual(self.league.mercy_rule_tier3_runs, 10)
        self.assertEqual(self.league.mercy_rule_tier3_inning, 5)
        self.assertEqual(self.league.game_time_limit_minutes, 60)
        self.assertEqual(self.league.no_new_inning_minutes, 55)


    def test_count_tracker_and_courtesy_foul(self):
        """Verifies 1-1 count start, ball/strike progression, and courtesy foul rule."""
        self.client.force_login(self.admin_user)
        self.league.sport = 'softball'
        self.league.softball_count_1_1_start = True
        self.league.allow_courtesy_foul = True
        self.league.save()

        g = Game.objects.create(
            season=self.season,
            team1=self.team1,
            team2=self.team2,
            date=timezone.now(),
            location="Diamond #3",
            status="in_progress"
        )
        g.ensure_lineups_initialized()
        g.reset_batter_count()
        g.save()
        self.assertEqual(g.balls, 1)
        self.assertEqual(g.strikes, 1)
        url = reverse('dugout_action', args=[g.id])

        # 1. Foul ball with 1 strike -> strikes become 2
        self.client.post(url, json.dumps({'action': 'count_foul'}), content_type='application/json')
        g.refresh_from_db()
        self.assertEqual(g.strikes, 2)
        self.assertFalse(g.courtesy_foul_used)

        # 2. Foul ball with 2 strikes -> COURTESY FOUL USED (safe, still at bat)
        resp = self.client.post(url, json.dumps({'action': 'count_foul'}), content_type='application/json')
        data = resp.json()
        self.assertTrue(data['courtesy_foul_used'])
        self.assertEqual(data['outs'], 0)

        # 3. Subsequent foul ball with 2 strikes -> STRIKE 3 OUT!
        resp = self.client.post(url, json.dumps({'action': 'count_foul'}), content_type='application/json')
        data = resp.json()
        self.assertEqual(data['outs'], 1)


    def test_basketball_fouls_and_volleyball_sets(self):
        """Verifies Basketball team fouls bonus levels and Volleyball set progression."""
        self.client.force_login(self.admin_user)
        # Basketball
        self.league.sport = 'basketball'
        self.league.save()
        gb = Game.objects.create(
            season=self.season, team1=self.team1, team2=self.team2,
            date=timezone.now(), location="Gym Court 1", status="in_progress"
        )
        url_b = reverse('dugout_action', args=[gb.id])

        # 6 team fouls -> no bonus
        for _ in range(6):
            self.client.post(url_b, json.dumps({'action': 'team_foul', 'team': 'team1'}), content_type='application/json')
        gb.refresh_from_db()
        self.assertEqual(gb.team1_fouls, 6)

        # 7th team foul -> opponent (team2) gets BONUS 1-and-1!
        resp = self.client.post(url_b, json.dumps({'action': 'team_foul', 'team': 'team1'}), content_type='application/json')
        data = resp.json()
        self.assertTrue(data['team2_bonus'])
        self.assertFalse(data['team2_double_bonus'])
        self.assertFalse(data['team1_bonus'])

        # 10th team foul -> opponent (team2) gets DOUBLE BONUS!
        for _ in range(3):
            resp = self.client.post(url_b, json.dumps({'action': 'team_foul', 'team': 'team1'}), content_type='application/json')
        data = resp.json()
        self.assertTrue(data['team2_double_bonus'])
        self.assertFalse(data['team1_double_bonus'])

        # Volleyball Set progression
        self.league.sport = 'volleyball'
        self.league.volleyball_set_cap = 27
        self.league.save()
        gv = Game.objects.create(
            season=self.season, team1=self.team1, team2=self.team2,
            date=timezone.now(), location="Volleyball Court", status="in_progress",
            team1_score=24, team2_score=20, current_set=1
        )
        url_v = reverse('dugout_action', args=[gv.id])
        resp_v = self.client.post(url_v, json.dumps({'action': 'volleyball_point', 'team': 'team1'}), content_type='application/json')
        data_v = resp_v.json()
        self.assertEqual(data_v['current_set'], 2)  # Set 1 won! Advanced to Set 2
        self.assertEqual(len(data_v['volleyball_sets']), 1)
        self.assertEqual(data_v['volleyball_sets'][0]['team1_score'], 25)


    def test_forfeit_and_rule_protest_logging(self):
        """Verifies 1-tap forfeit recording and rule protest audit trail snapshots."""
        self.client.force_login(self.admin_user)
        self.league.sport = 'softball'
        self.league.save()
        g = Game.objects.create(
            season=self.season, team1=self.team1, team2=self.team2,
            date=timezone.now(), location="Diamond #4", status="in_progress"
        )
        url = reverse('dugout_action', args=[g.id])

        # 1. Rule Protest
        resp_protest = self.client.post(url, json.dumps({
            'action': 'flag_dispute',
            'notes': 'Coach protested infield fly rule on runner leaving 1B'
        }), content_type='application/json')
        self.assertEqual(resp_protest.status_code, 200)
        g.refresh_from_db()
        self.assertTrue(any(e.get('action') == 'rule_protest' for e in g.score_audit_log))

        # 2. Forfeit: Award forfeit to Team 1
        resp_forfeit = self.client.post(url, json.dumps({
            'action': 'record_forfeit',
            'winner_id': self.team1.id,
            'notes': 'Opponent did not have enough players by 15 mins after start'
        }), content_type='application/json')
        self.assertEqual(resp_forfeit.status_code, 200)
        g.refresh_from_db()
        self.assertTrue(g.is_forfeit)
        self.assertEqual(g.forfeit_winner, self.team1)
        self.assertEqual(g.status, 'completed')
        self.assertEqual(g.team1_score, 7)  # Standard softball forfeit score
        self.assertEqual(g.team2_score, 0)

    def test_leaderboard_all_metrics_sport_filter_and_reverse_season_order(self):
        older_season = Season.objects.create(
            league=self.league,
            name="Winter Fellowship 2024",
            start_date=date(2024, 1, 10),
            end_date=date(2024, 3, 10),
            current=False,
        )
        softball_league = League.objects.create(
            name="Summer Church Softball",
            sport="softball",
            admin=self.admin_user,
            description="Co-ed summer softball",
        )
        softball_season = Season.objects.create(
            league=softball_league,
            name="Summer Slugfest 2027",
            start_date=date(2027, 6, 1),
            end_date=date(2027, 8, 15),
            current=True,
        )
        game = Game.objects.create(
            season=self.season,
            team1=self.team1,
            team2=self.team2,
            date=timezone.now(),
            location="Gym A",
            status='completed',
        )
        PlayerGameStat.objects.create(game=game, player=self.player_user, team=self.team1, category='Points', value=22)
        PlayerGameStat.objects.create(game=game, player=self.player_user, team=self.team1, category='Rebounds', value=9)

        resp = self.client.get(reverse('leaderboard') + f"?sport={self.league.sport}&season={self.season.id}")
        self.assertEqual(resp.status_code, 200)
        self.assertNotContains(resp, "Filter Leaders")
        self.assertNotContains(resp, 'id="category-select"')
        self.assertContains(resp, 'id="sport-select"')
        self.assertContains(resp, 'id="season-select"')
        # All basketball metric columns shown
        for metric_name in ('Points', 'Rebounds', 'Assists', 'Steals', 'Three-Pointers Made'):
            self.assertContains(resp, metric_name)
        self.assertContains(resp, "22")
        self.assertContains(resp, "9")
        # Seasons reverse-sorted newest first (self.season before 2024 older_season)
        season_ids = [s.id for s in resp.context['seasons']]
        self.assertEqual(season_ids, [self.season.id, older_season.id])

        # Filtering by softball switches seasons and metric columns
        sb_team1 = Team.objects.create(name="Grace Bats", league=softball_league, season=softball_season, church=self.church, captain=self.coach_user)
        sb_team2 = Team.objects.create(name="Grace Gloves", league=softball_league, season=softball_season, church=self.church, captain=self.coach_user)
        sb_game = Game.objects.create(season=softball_season, team1=sb_team1, team2=sb_team2, date=timezone.now(), location="Field 1", status='completed')
        PlayerGameStat.objects.create(game=sb_game, player=self.player_user, team=sb_team1, category='Hits', value=3)

        resp_sb = self.client.get(reverse('leaderboard') + "?sport=softball")
        self.assertEqual(resp_sb.status_code, 200)
        self.assertEqual(resp_sb.context['selected_season'].id, softball_season.id)
        self.assertEqual([s.id for s in resp_sb.context['seasons']], [softball_season.id])
        self.assertContains(resp_sb, "Hits")
        self.assertContains(resp_sb, "Home Runs")

    def test_completed_game_shows_readonly_box_score_and_hides_live_controls(self):
        self.team1.players.add(self.player_user)
        game = Game.objects.create(
            season=self.season,
            team1=self.team1,
            team2=self.team2,
            date=timezone.now(),
            location="Main Gym",
            status='completed',
            team1_score=64,
            team2_score=58,
            score_confirmed=True,
        )
        PlayerGameStat.objects.create(game=game, player=self.player_user, team=self.team1, category='Points', value=18)

        # Participating coach sees Read-Only Box Score and Sportsmanship Modal, not live editing controls
        self.client.force_login(self.coach_user)
        resp = self.client.get(reverse('game_detail', args=[game.id]))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Game Box Score")
        self.assertContains(resp, "Read-Only")
        self.assertContains(resp, "18")
        self.assertContains(resp, "Share Game Link")
        self.assertContains(resp, 'id="sportsmanshipModal"')
        self.assertNotContains(resp, "Edit Lineup")
        self.assertNotContains(resp, "Are you playing in this game?")
        self.assertNotContains(resp, "Open Dugout Console")
        self.assertNotContains(resp, "Live Public GameCast")

        # Coach with 1 opposing team is auto-locked to opponent
        rateable_ids = [t.id for t in resp.context['rateable_teams']]
        self.assertEqual(rateable_ids, [self.team2.id])

        # Player cannot see Sportsmanship rating modal or Log Player Stat
        self.client.force_login(self.player_user)
        resp_p = self.client.get(reverse('game_detail', args=[game.id]))
        self.assertEqual(resp_p.status_code, 200)
        self.assertNotContains(resp_p, 'id="sportsmanshipModal"')
        self.assertNotContains(resp_p, "Log Player Stat")

    def test_sportsmanship_gating_split_review_and_action_center(self):
        coach2 = CustomUser.objects.create_user(
            username="coach_lions",
            password="password123",
            role="coach",
            church=self.church,
            waiver_signed=False,
        )
        self.team2.captain = coach2
        self.team2.save(update_fields=['captain'])

        ref_assigned = CustomUser.objects.create_user(
            username="ref_assigned",
            password="password123",
            role="referee",
            church=self.church,
        )
        ref_other = CustomUser.objects.create_user(
            username="ref_other",
            password="password123",
            role="referee",
            church=self.church,
        )

        game = Game.objects.create(
            season=self.season,
            team1=self.team1,
            team2=self.team2,
            date=timezone.now(),
            location="Main Gym",
            status='completed',
            team1_score=50,
            team2_score=48,
            score_confirmed=True,
        )
        GameOfficialAssignment.objects.create(game=game, official=ref_assigned, role='referee', status='confirmed')

        # 1. Player & unassigned referee are blocked from rating
        for blocked_user in (self.player_user, ref_other):
            self.client.force_login(blocked_user)
            self.client.post(reverse('submit_sportsmanship_rating', args=[game.id]), {
                'rated_team_id': str(self.team2.id),
                'score': '1',
                'respect_for_officials': '1',
                'bench_conduct': '1',
            })
        self.assertEqual(GameSportsmanshipRating.objects.filter(game=game).count(), 0)

        # 2. Coach cannot rate own team, can rate opposing team (5 stars)
        self.client.force_login(self.coach_user)
        self.client.post(reverse('submit_sportsmanship_rating', args=[game.id]), {
            'rated_team_id': str(self.team1.id),
            'score': '5',
            'respect_for_officials': '5',
            'bench_conduct': '5',
        })
        self.assertEqual(GameSportsmanshipRating.objects.filter(game=game, evaluator=self.coach_user).count(), 0)

        self.client.post(reverse('submit_sportsmanship_rating', args=[game.id]), {
            'rated_team_id': str(self.team2.id),
            'score': '5',
            'respect_for_officials': '5',
            'bench_conduct': '5',
            'notes': 'Great team spirit',
        })
        self.assertEqual(GameSportsmanshipRating.objects.filter(game=game, evaluator=self.coach_user, rated_team=self.team2).count(), 1)

        # 3. Assigned official rates team2 low (2 stars) -> triggers Split Review (>= 2 star gap vs coach's 5)
        self.client.force_login(ref_assigned)
        self.client.post(reverse('submit_sportsmanship_rating', args=[game.id]), {
            'rated_team_id': str(self.team2.id),
            'score': '2',
            'respect_for_officials': '2',
            'bench_conduct': '2',
            'notes': 'Disagreed with coach view',
        })

        self.client.force_login(self.admin_user)
        dash_resp = self.client.get(reverse('manage_sportsmanship_dashboard', args=[self.league.id]))
        self.assertEqual(dash_resp.status_code, 200)
        self.assertContains(dash_resp, "Split Review")
        team2_summary = next(row for row in dash_resp.context['teams_summary'] if row['team'].id == self.team2.id)
        self.assertEqual(team2_summary['split_review_count'], 1)

        # 4. Action Center surfaces pending sportsmanship review + unsigned waiver + unpaid dues for coach2
        SeasonRegistration.objects.create(player=coach2, season=self.season, preferred_team=self.team2, dues_paid=False, waiver_agreed=False)
        self.client.force_login(coach2)
        home_resp = self.client.get(reverse('league_list'))
        self.assertEqual(home_resp.status_code, 200)
        self.assertGreaterEqual(home_resp.context['action_center_count'], 3)
        self.assertContains(home_resp, "Rate Sportsmanship:")
        self.assertContains(home_resp, "Sign Liability Waiver")
        self.assertContains(home_resp, "Pay Season Dues:")

    def test_48h_dispute_window_and_playing_under_protest_workflow(self):
        coach2 = CustomUser.objects.create_user(
            username="coach2_protest", password="password123", role="coach", church=self.church
        )
        self.team2.captain = coach2
        self.team2.save(update_fields=['captain'])
        ref = CustomUser.objects.create_user(
            username="ref_protest", password="password123", role="referee", church=self.church
        )

        # Active game noted Playing Under Protest with live snapshot
        active_game = Game.objects.create(
            season=self.season,
            team1=self.team1,
            team2=self.team2,
            date=timezone.now(),
            location="Field 2",
            status='in_progress',
            team1_score=4,
            team2_score=3,
            current_inning=5,
            outs=1,
        )
        GameOfficialAssignment.objects.create(game=active_game, official=ref, role='referee', status='confirmed')

        self.client.force_login(coach2)
        protest_resp = self.client.post(reverse('note_game_protest', args=[active_game.id]), {
            'protesting_team_id': str(self.team2.id),
            'rule_or_call': 'Infield fly rule misapplied with 1 out',
            'description': 'Runners on 1st and 2nd in top of 5th',
        })
        self.assertEqual(protest_resp.status_code, 302)
        active_game.refresh_from_db()
        self.assertTrue(active_game.played_under_protest)
        self.assertFalse(active_game.protest_resolved)
        self.assertEqual(active_game.protest_details['snapshot']['current_inning'], 5)
        self.assertEqual(active_game.protest_details['snapshot']['outs'], 1)
        self.assertEqual(active_game.protest_details['protesting_team_id'], self.team2.id)

        # Schedule shows Under Protest indicator
        sched_resp = self.client.get(reverse('season_detail', args=[self.season.id]))
        self.assertContains(sched_resp, "Under Protest")

        # Coach finalizes game -> status='completed' -> still pending protest review
        active_game.submit_score(self.coach_user, 6, 4)
        active_game.save()

        # Assigned official submits statement
        self.client.force_login(ref)
        stmt_resp = self.client.post(reverse('add_official_statement', args=[active_game.id]), {
            'official_statement': 'Confirmed 1 out at time of infield fly call.',
        })
        self.assertEqual(stmt_resp.status_code, 302)
        active_game.refresh_from_db()
        self.assertIn("Confirmed 1 out at time of infield fly call.", active_game.official_dispute_statement)

        # Commissioner Action Center surfaces unresolved protest
        self.client.force_login(self.admin_user)
        ac_resp = self.client.get(reverse('league_list'))
        self.assertContains(ac_resp, "Under Protest:")

        # Commissioner upholds/dismisses protest and resolves
        res_resp = self.client.post(reverse('resolve_score_dispute', args=[active_game.id]), {
            'team1_score': 6,
            'team2_score': 4,
            'protest_outcome': 'dismissed',
            'resolution_notes': 'Rule applied properly; final score stands.',
        })
        self.assertEqual(res_resp.status_code, 302)
        active_game.refresh_from_db()
        self.assertTrue(active_game.protest_resolved)
        self.assertEqual(active_game.protest_details['resolution_outcome'], 'dismissed')

        # Old completed game (> 48h ago) blocks coach dispute while allowing commissioner dispute
        old_game = Game.objects.create(
            season=self.season,
            team1=self.team1,
            team2=self.team2,
            date=timezone.now() - timedelta(days=5),
            location="Field 2",
            status='completed',
            team1_score=10,
            team2_score=2,
            score_submitted_at=timezone.now() - timedelta(hours=60),
            score_confirmed=True,
        )
        self.client.force_login(coach2)
        self.client.post(reverse('dispute_game_score', args=[old_game.id]), {
            'dispute_category': 'forfeit',
            'dispute_notes': 'Late protest',
        })
        old_game.refresh_from_db()
        self.assertEqual(old_game.status, 'completed')

        self.client.force_login(self.admin_user)
        self.client.post(reverse('dispute_game_score', args=[old_game.id]), {
            'dispute_category': 'forfeit',
            'dispute_notes': 'Commissioner reopened forfeit review',
        })
        old_game.refresh_from_db()
        self.assertEqual(old_game.status, 'disputed')
        self.assertEqual(old_game.dispute_category, 'forfeit')
        ac_dispute = self.client.get(reverse('league_list'))
        self.assertContains(ac_dispute, "Forfeit / No-Show Challenge:")




class FlagFootballConsoleTests(BaseLeagueTestCase):
    """Verify Flag Football field length, drive/down/yardline mechanics, PATs, turnovers, and halves."""

    def _create_flag_game(self, field_length=60):
        flag_league = League.objects.create(
            name=f"Church Flag {field_length}",
            sport="flag_football",
            flag_field_length=field_length,
            admin=self.admin_user,
            description="7v7 church flag football",
        )
        flag_season = Season.objects.create(
            league=flag_league,
            name="Fall Flag 2026",
            start_date=date.today(),
            end_date=date.today() + timedelta(days=60),
            current=True,
        )
        t_home = Team.objects.create(
            name="Hope Warriors",
            league=flag_league,
            season=flag_season,
            church=self.church,
            captain=self.coach_user,
        )
        t_away = Team.objects.create(
            name="Hope Ironmen",
            league=flag_league,
            season=flag_season,
            church=self.church,
            captain=self.admin_user,
        )
        game = Game.objects.create(
            season=flag_season,
            team1=t_home,
            team2=t_away,
            date=timezone.now(),
            location="Riverfront Field A",
            status="in_progress",
            inning_half="top",  # Away (team2) starts with possession
        )
        return flag_league, game

    def test_flag_touchdown_pat_variants_and_undo(self):
        from leagues.services.scoring_engine import apply_scoring_action, serialize_game_state

        _, game = self._create_flag_game(field_length=60)
        init_state = serialize_game_state(game)
        self.assertEqual(init_state["flag_field_length"], 60)
        self.assertEqual(init_state["flag_possession_team"], "team2")
        self.assertEqual(init_state["flag_yardline_label"], "Own 10")

        # Touchdown (+6) sets PAT pending for Away (team2)
        _, state = apply_scoring_action(game, "flag_touchdown", {})
        self.assertEqual(state["team2_score"], 6)
        self.assertTrue(state["flag_pat_pending"])
        self.assertEqual(state["flag_pat_team"], "team2")
        self.assertTrue(state["play_by_play"][0].startswith("[H1] "))

        # Undo restores score and clears PAT pending
        _, state = apply_scoring_action(game, "undo", {})
        self.assertEqual(state["team2_score"], 0)
        self.assertFalse(state["flag_pat_pending"])
        self.assertEqual(state["flag_pat_team"], "")

        # Re-score TD and convert +2 PAT -> flips possession to Home (team1) at Own 10
        apply_scoring_action(game, "flag_touchdown", {})
        _, state = apply_scoring_action(game, "flag_pat", {"result": "2pt"})
        self.assertEqual(state["team2_score"], 8)
        self.assertFalse(state["flag_pat_pending"])
        self.assertEqual(state["inning_half"], "bottom")
        self.assertEqual(state["flag_possession_team"], "team1")
        self.assertEqual(state["flag_down"], 1)
        self.assertEqual(state["flag_yardline"], 10)

        # Home TD + 1pt PAT
        apply_scoring_action(game, "flag_touchdown", {})
        _, state = apply_scoring_action(game, "flag_pat", {"result": "1pt"})
        self.assertEqual(state["team1_score"], 7)
        self.assertEqual(state["inning_half"], "top")

        # Away TD + Defensive PAT Return (+2 for team1)
        apply_scoring_action(game, "flag_touchdown", {})
        _, state = apply_scoring_action(game, "flag_pat", {"result": "def_return"})
        self.assertEqual(state["team2_score"], 14)
        self.assertEqual(state["team1_score"], 9)
        self.assertEqual(state["inning_half"], "bottom")

    def test_flag_downs_turnover_midfield_pick_six_safety_and_halves(self):
        from leagues.services.scoring_engine import apply_scoring_action

        _, game = self._create_flag_game(field_length=80)

        # Crossing midfield (40 yds) on 3rd down auto-resets to 1st down
        apply_scoring_action(game, "flag_next_down", {})
        apply_scoring_action(game, "flag_next_down", {})
        self.assertEqual(game.flag_down, 3)
        _, state = apply_scoring_action(game, "flag_set_yardline", {"yardline": 42})
        self.assertEqual(state["flag_down"], 1)
        self.assertEqual(state["flag_yardline_label"], "Opp 38")

        # Advancing past 4th down auto-triggers Turnover on Downs with mirrored yardline (80 - 42 = 38)
        apply_scoring_action(game, "flag_next_down", {})  # 2nd
        apply_scoring_action(game, "flag_next_down", {})  # 3rd
        apply_scoring_action(game, "flag_next_down", {})  # 4th
        _, state = apply_scoring_action(game, "flag_next_down", {})  # Turnover on Downs
        self.assertEqual(state["inning_half"], "bottom")
        self.assertEqual(state["flag_down"], 1)
        self.assertEqual(state["flag_yardline"], 38)
        self.assertIn("Turnover on Downs", state["play_by_play"][0])

        # Punt resets opponent to Own 10
        _, state = apply_scoring_action(game, "flag_turnover", {"kind": "punt"})
        self.assertEqual(state["inning_half"], "top")
        self.assertEqual(state["flag_yardline"], 10)

        # Interception flips possession and yardline
        apply_scoring_action(game, "flag_set_yardline", {"yardline": 50})
        _, state = apply_scoring_action(game, "flag_turnover", {"kind": "interception"})
        self.assertEqual(state["inning_half"], "bottom")
        self.assertEqual(state["flag_yardline"], 30)

        # Pick-Six gives defense (+6 to team2) and PAT pending for team2
        _, state = apply_scoring_action(game, "flag_pick_six", {})
        self.assertEqual(state["team2_score"], 6)
        self.assertTrue(state["flag_pat_pending"])
        self.assertEqual(state["flag_pat_team"], "team2")
        apply_scoring_action(game, "flag_pat", {"result": "fail"})

        # Safety gives defense (+2 to team2) and flips possession to team2 at Own 10
        _, state = apply_scoring_action(game, "flag_safety", {})
        self.assertEqual(state["team2_score"], 8)
        self.assertEqual(state["inning_half"], "top")
        self.assertEqual(state["flag_yardline"], 10)

        # Halves, timeout reset at halftime, and OT tag
        apply_scoring_action(game, "use_timeout", {"team": "team1"})
        self.assertEqual(game.team1_timeouts_remaining, 2)
        _, state = apply_scoring_action(game, "advance_period", {})
        self.assertEqual(state["current_inning"], 2)
        self.assertEqual(state["team1_timeouts_remaining"], 3)
        self.assertTrue(state["play_by_play"][0].startswith("[H2] "))

        _, state = apply_scoring_action(game, "advance_period", {})
        self.assertEqual(state["current_inning"], 3)
        self.assertTrue(state["play_by_play"][0].startswith("[OT 1] "))

    def test_flag_50_yard_field_start_and_league_setting_persistence(self):
        from leagues.services.scoring_engine import apply_scoring_action

        flag_league, game = self._create_flag_game(field_length=50)
        self.assertEqual(flag_league.period_label, "Half")
        apply_scoring_action(game, "flag_touchdown", {})
        _, state = apply_scoring_action(game, "flag_pat", {"result": "fail"})
        self.assertEqual(state["flag_yardline"], 5)

    def test_ref_timer_view_and_flag_ref_events(self):
        from leagues.services.scoring_engine import apply_scoring_action, serialize_game_state

        _, game = self._create_flag_game(field_length=60)

        # Unauthorized player is blocked/redirected from RefTimerView
        self.client.force_login(self.player_user)
        unauth_resp = self.client.get(reverse("ref_timer", args=[game.id]))
        self.assertIn(unauth_resp.status_code, (302, 403))

        # Authorized coach/commissioner renders RefTimerView (200 OK)
        self.client.force_login(self.admin_user)
        ok_resp = self.client.get(reverse("ref_timer", args=[game.id]))
        self.assertEqual(ok_resp.status_code, 200)
        self.assertContains(ok_resp, "SNAP (PLAY LIVE)")
        self.assertContains(ok_resp, "Pass / Throw Clock")

        # Clock update serializes elapsed time accurately
        _, state = apply_scoring_action(game, "clock_update", {"remaining": 600, "running": True})
        self.assertTrue(state["clock_running"])
        self.assertLessEqual(state["clock_seconds_remaining"], 600)
        self.assertIsNotNone(state["clock_last_started_at"])

        game.clock_last_started_at = timezone.now() - timedelta(seconds=12)
        game.save(update_fields=["clock_last_started_at"])
        live_state = serialize_game_state(game)
        self.assertLessEqual(live_state["clock_seconds_remaining"], 588)

        # Play type + down advance event
        _, state = apply_scoring_action(game, "flag_ref_event", {"event": "pass_complete", "advance_down": True})
        self.assertEqual(state["flag_down"], 2)
        self.assertIn("Pass Complete", state["play_by_play"][0])

        # Delay of Game (-5 yds) penalty clamps safely & logs penalty
        apply_scoring_action(game, "flag_set_yardline", {"yardline": 20})
        _, state = apply_scoring_action(game, "flag_ref_event", {"event": "delay_of_game", "yard_delta": -5})
        self.assertEqual(state["flag_yardline"], 15)
        self.assertIn("Delay of Game (-5 yds)", state["play_by_play"][0])

        # Pass Interference grants automatic 1st down
        apply_scoring_action(game, "flag_next_down", {})
        _, state = apply_scoring_action(game, "flag_ref_event", {"event": "pass_interference"})
        self.assertEqual(state["flag_down"], 1)
        self.assertIn("Pass Interference", state["play_by_play"][0])


class PracticeSandboxTests(BaseLeagueTestCase):
    """Verify Practice Sandbox reuses the real console/engine with strict user & league isolation."""

    def test_guest_redirected_from_practice_sandbox(self):
        self.client.logout()
        resp = self.client.get(reverse("practice_sandbox"))
        self.assertEqual(resp.status_code, 302)
        self.assertIn("/login", resp.url)

    def test_logged_in_player_can_score_and_reset_practice_game(self):
        self.client.force_login(self.player_user)
        resp = self.client.get(reverse("practice_sandbox") + "?sport=flag_football")
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "PRACTICE SANDBOX")
        self.assertContains(resp, "Ref Timers")

        practice_game = Game.objects.filter(
            is_practice=True,
            active_scorer=self.player_user,
            season__league__sport="flag_football",
        ).first()
        self.assertIsNotNone(practice_game)

        # Player can score actions on their own practice game
        act_resp = self.client.post(
            reverse("dugout_action", args=[practice_game.id]),
            data=json.dumps({"action": "flag_touchdown"}),
            content_type="application/json",
        )
        self.assertEqual(act_resp.status_code, 200)
        practice_game.refresh_from_db()
        self.assertEqual(practice_game.team2_score, 6)

        # Reset clears score back to 0
        reset_resp = self.client.get(reverse("practice_sandbox") + "?sport=flag_football&reset=1")
        self.assertEqual(reset_resp.status_code, 200)
        practice_game.refresh_from_db()
        self.assertEqual(practice_game.team2_score, 0)
        self.assertEqual(practice_game.team1_score, 0)

    def test_practice_games_isolated_per_user_and_hidden_from_public_lists(self):
        self.client.force_login(self.player_user)
        self.client.get(reverse("practice_sandbox") + "?sport=softball")

        self.client.force_login(self.coach_user)
        self.client.get(reverse("practice_sandbox") + "?sport=softball")

        p_game = Game.objects.get(is_practice=True, active_scorer=self.player_user, season__league__sport="softball")
        c_game = Game.objects.get(is_practice=True, active_scorer=self.coach_user, season__league__sport="softball")
        self.assertNotEqual(p_game.id, c_game.id)

        # Practice leagues and games do not appear in league_list or home
        self.client.logout()
        ll_resp = self.client.get(reverse("league_list"))
        self.assertEqual(ll_resp.status_code, 200)
        self.assertNotContains(ll_resp, "Practice Sandbox")

        home_resp = self.client.get(reverse("home"))
        self.assertEqual(home_resp.status_code, 200)
        self.assertNotContains(home_resp, "Grace Fellowship (Home)")

    def test_softball_practice_sandbox_initializes_lineup_and_next_batter(self):
        self.client.force_login(self.player_user)
        resp = self.client.get(reverse("practice_sandbox") + "?sport=softball")
        self.assertEqual(resp.status_code, 200)

        sb_game = Game.objects.get(
            is_practice=True,
            active_scorer=self.player_user,
            season__league__sport="softball",
        )
        self.assertIsNotNone(sb_game.current_batter)
        first_batter_id = sb_game.current_batter_id
        self.assertGreaterEqual(sb_game.lineup_entries.filter(team=sb_game.team1).count(), 6)
        self.assertGreaterEqual(sb_game.lineup_entries.filter(team=sb_game.team2).count(), 6)

        next_resp = self.client.post(
            reverse("dugout_action", args=[sb_game.id]),
            data=json.dumps({"action": "next_batter"}),
            content_type="application/json",
        )
        self.assertEqual(next_resp.status_code, 200)
        sb_game.refresh_from_db()
        self.assertIsNotNone(sb_game.current_batter)
        self.assertNotEqual(sb_game.current_batter_id, first_batter_id)


class PickleballConsoleTests(BaseLeagueTestCase):
    """Verify Pickleball side-out scoring, 0-0-2 start, 11 win-by-2, Singles toggle, and Undo."""

    def setUp(self):
        super().setUp()
        self.user = self.player_user
        self.client.force_login(self.user)
        self.client.get(reverse("practice_sandbox") + "?sport=pickleball")
        self.game = Game.objects.get(
            is_practice=True,
            active_scorer=self.user,
            season__league__sport="pickleball",
        )

    def _post(self, action, **extra):
        payload = {"action": action, **extra}
        return self.client.post(
            reverse("dugout_action", args=[self.game.id]),
            data=json.dumps(payload),
            content_type="application/json",
        )

    def test_pickleball_doubles_sideout_win_by_2_and_undo(self):
        # Starts at 0-0-2 with Away serving
        self.assertEqual(self.game.pickleball_server_number, 2)
        self.assertFalse(self.game.pickleball_is_singles)
        self.assertEqual(self.game.volleyball_serving_team_id, self.game.team2_id)

        # First point goes to Away (1-0-2)
        resp = self._post("pickleball_point")
        self.assertEqual(resp.status_code, 200)
        state = resp.json()
        self.assertEqual(state["team2_score"], 1)
        self.assertEqual(state["team1_score"], 0)
        self.assertEqual(state["pickleball_score_call"], "1 \u2013 0 \u2013 2")

        # Fault on Server 2 -> Side Out to Home at Server 1
        resp = self._post("pickleball_fault")
        state = resp.json()
        self.assertEqual(state["volleyball_serving_team_id"], self.game.team1_id)
        self.assertEqual(state["pickleball_server_number"], 1)
        self.assertEqual(state["pickleball_score_call"], "0 \u2013 1 \u2013 1")

        # Fault on Server 1 -> stays Home, moves to Server 2
        resp = self._post("pickleball_fault")
        state = resp.json()
        self.assertEqual(state["volleyball_serving_team_id"], self.game.team1_id)
        self.assertEqual(state["pickleball_server_number"], 2)

        # Undo restores Server 1
        resp = self._post("undo")
        state = resp.json()
        self.assertEqual(state["pickleball_server_number"], 1)

        # Side out back to Away via Server 2 fault
        self._post("pickleball_fault")  # -> Server 2
        resp = self._post("pickleball_fault")  # -> Side Out to Away
        state = resp.json()
        self.assertEqual(state["volleyball_serving_team_id"], self.game.team2_id)
        self.assertEqual(state["pickleball_server_number"], 1)

        # Score to 10-10 to test win-by-2
        self.game.refresh_from_db()
        self.game.team2_score = 10
        self.game.team1_score = 10
        self.game.save()

        # 11-10 does NOT end game yet
        resp = self._post("pickleball_point")
        state = resp.json()
        self.assertEqual(state["current_set"], 1)
        self.assertEqual(state["team2_score"], 11)

        # 12-10 wins Game 1 and advances to Game 2 at 0-0-2
        resp = self._post("pickleball_point")
        state = resp.json()
        self.assertEqual(state["current_set"], 2)
        self.assertEqual(state["team1_score"], 0)
        self.assertEqual(state["team2_score"], 0)
        self.assertEqual(state["pickleball_server_number"], 2)
        self.assertEqual(len(state["volleyball_sets"]), 1)
        self.assertEqual(state["volleyball_sets"][0]["away"], 12)
        self.assertEqual(state["volleyball_sets"][0]["home"], 10)

    def test_pickleball_singles_toggle_immediate_sideout(self):
        resp = self._post("pickleball_toggle_format")
        self.assertEqual(resp.status_code, 200)
        state = resp.json()
        self.assertTrue(state["pickleball_is_singles"])
        self.assertEqual(state["pickleball_score_call"], "0 \u2013 0")

        # Fault in Singles immediately flips serve to Home
        resp = self._post("pickleball_fault")
        state = resp.json()
        self.assertEqual(state["volleyball_serving_team_id"], self.game.team1_id)


class CornholeConsoleTests(BaseLeagueTestCase):
    """Verify Cornhole cancellation scoring, honors, Bust-to-15, and Undo."""

    def setUp(self):
        super().setUp()
        self.user = self.player_user
        self.client.force_login(self.user)
        self.client.get(reverse("practice_sandbox") + "?sport=cornhole")
        self.game = Game.objects.get(
            is_practice=True,
            active_scorer=self.user,
            season__league__sport="cornhole",
        )

    def _post(self, action, **extra):
        return self.client.post(
            reverse("dugout_action", args=[self.game.id]),
            data=json.dumps({"action": action, **extra}),
            content_type="application/json",
        )

    def test_cornhole_cancellation_wash_honors_and_undo(self):
        self.assertEqual(self.game.volleyball_serving_team_id, self.game.team2_id)
        self.assertEqual(self.game.current_inning, 1)

        # Round 1: Away 2 in / 1 on (7 pts), Home 1 in / 1 on (4 pts) -> Away +3, Round 2, Away honors
        resp = self._post("cornhole_submit_round", away_in=2, away_on=1, home_in=1, home_on=1)
        self.assertEqual(resp.status_code, 200)
        state = resp.json()
        self.assertEqual(state["team2_score"], 3)
        self.assertEqual(state["team1_score"], 0)
        self.assertEqual(state["current_inning"], 2)
        self.assertEqual(state["volleyball_serving_team_id"], self.game.team2_id)

        # Round 2: Wash (1 in / 1 on each = 4-4) -> scores unchanged, Round 3
        resp = self._post("cornhole_submit_round", away_in=1, away_on=1, home_in=1, home_on=1)
        state = resp.json()
        self.assertEqual(state["team2_score"], 3)
        self.assertEqual(state["team1_score"], 0)
        self.assertEqual(state["current_inning"], 3)

        # Round 3: Home 3 in / 0 on (9 pts) vs Away 1 in / 1 on (4 pts) -> Home +5, Home honors
        resp = self._post("cornhole_submit_round", away_in=1, away_on=1, home_in=3, home_on=0)
        state = resp.json()
        self.assertEqual(state["team1_score"], 5)
        self.assertEqual(state["volleyball_serving_team_id"], self.game.team1_id)

        # Undo restores Round 3 -> Round 3 not scored, Away honors
        resp = self._post("undo")
        state = resp.json()
        self.assertEqual(state["team1_score"], 0)
        self.assertEqual(state["current_inning"], 3)
        self.assertEqual(state["volleyball_serving_team_id"], self.game.team2_id)

    def test_cornhole_bust_to_15(self):
        self.game.team1_score = 19
        self.game.save()

        resp = self._post("cornhole_toggle_bust")
        self.assertTrue(resp.json()["cornhole_bust_to_15"])

        # Home scores +4 -> 23 -> busts back to 15
        resp = self._post("cornhole_submit_round", away_in=0, away_on=0, home_in=1, home_on=1)
        state = resp.json()
        self.assertEqual(state["team1_score"], 15)

