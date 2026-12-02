from datetime import date, timedelta
from django.test import TestCase
from django.urls import reverse
from core.models import Announcement, Church
from leagues.forms import LeagueForm, SeasonRegistrationForm
from leagues.models import League, Season, Team, SeasonRegistration, LeagueVenue, SeasonExpense
from users.models import CustomUser, UserRoleAssignment


class TestLeagueAndSeasonPolishCase(TestCase):
    def setUp(self):
        self.church = Church.objects.create(name="Grace Fellowship", city="Greenville", state="SC")
        self.admin_user = CustomUser.objects.create_user(
            username="overall_commish",
            email="overall@sportsball.local",
            password="password123",
            first_name="Paul",
            last_name="Andrews",
            role="admin",
        )
        self.league_commish = CustomUser.objects.create_user(
            username="league_commish",
            email="league@sportsball.local",
            password="password123",
            first_name="Sarah",
            last_name="Commish",
            role="league_admin",
        )
        self.male_player = CustomUser.objects.create_user(
            username="male_player",
            email="male@sportsball.local",
            password="password123",
            first_name="Mark",
            last_name="Davis",
            role="player",
            gender="M",
            church=self.church,
        )
        self.female_player = CustomUser.objects.create_user(
            username="female_player",
            email="female@sportsball.local",
            password="password123",
            first_name="Hannah",
            last_name="Scott",
            role="player",
            gender="F",
            church=self.church,
        )
        self.blank_gender_player = CustomUser.objects.create_user(
            username="blank_gender",
            email="blank@sportsball.local",
            password="password123",
            first_name="Alex",
            last_name="Reed",
            role="player",
            gender="",
            church=self.church,
        )

        self.mens_league = League.objects.create(
            name="Men's Basketball",
            sport="basketball",
            gender_division="mens",
            description="Men's 5v5 basketball",
            admin=self.admin_user,
        )
        self.womens_league = League.objects.create(
            name="Women's Volleyball",
            sport="volleyball",
            gender_division="womens",
            description="Women's 6v6 volleyball",
            admin=self.admin_user,
        )
        self.coed_league = League.objects.create(
            name="Co-Ed Softball",
            sport="softball",
            gender_division="coed",
            description="Co-Ed fellowship softball",
            admin=self.admin_user,
        )

        today = date.today()
        self.mens_season = Season.objects.create(
            league=self.mens_league,
            name="Spring Men's",
            start_date=today,
            end_date=today + timedelta(days=60),
            current=True,
            registration_open=True,
            registration_fee=35.00,
        )
        self.coed_season = Season.objects.create(
            league=self.coed_league,
            name="Summer Softball",
            start_date=today,
            end_date=today + timedelta(days=60),
            current=True,
            registration_open=True,
            registration_fee=25.00,
        )
        self.mens_team = Team.objects.create(
            name="Grace Warriors",
            league=self.mens_league,
            season=self.mens_season,
            church=self.church,
            captain=self.male_player,
        )

    def test_league_form_filters_admin_to_commissioners_and_committee(self):
        form = LeagueForm()
        admin_ids = set(form.fields['admin'].queryset.values_list('id', flat=True))
        self.assertIn(self.admin_user.id, admin_ids)
        self.assertIn(self.league_commish.id, admin_ids)
        self.assertNotIn(self.male_player.id, admin_ids)

    def test_league_crud_and_commissioner_role_sync(self):
        self.client.force_login(self.admin_user)

        # Edit league: change commissioner from overall_commish -> league_commish
        resp = self.client.post(
            reverse('edit_league', args=[self.mens_league.id]),
            {
                'name': "Men's Fellowship Basketball",
                'sport': 'basketball',
                'gender_division': 'mens',
                'admin': self.league_commish.id,
                'description': 'Updated description',
                'rules': 'Rule 1',
                'discord_webhook_url': '',
            },
        )
        self.assertEqual(resp.status_code, 302)
        self.mens_league.refresh_from_db()
        self.assertEqual(self.mens_league.admin_id, self.league_commish.id)
        self.assertTrue(
            UserRoleAssignment.objects.filter(
                user=self.league_commish, role='league_admin', league=self.mens_league, is_active=True
            ).exists()
        )

        # Toggle inactive hides league from public non-admins
        self.client.post(reverse('toggle_league_active', args=[self.mens_league.id]))
        self.mens_league.refresh_from_db()
        self.assertFalse(self.mens_league.is_active)

        self.client.logout()
        self.client.force_login(self.male_player)
        public_list = self.client.get(reverse('league_list'))
        self.assertNotContains(public_list, "Men&#x27;s Fellowship Basketball")
        self.assertNotContains(public_list, "Men's Fellowship Basketball")

        # Delete league
        self.client.force_login(self.admin_user)
        del_resp = self.client.post(reverse('delete_league', args=[self.womens_league.id]))
        self.assertEqual(del_resp.status_code, 302)
        self.assertFalse(League.objects.filter(id=self.womens_league.id).exists())

    def test_season_crud_and_merged_standings_detail(self):
        self.client.force_login(self.admin_user)

        edit_resp = self.client.post(
            reverse('edit_season', args=[self.coed_season.id]),
            {
                'name': 'Fall Co-Ed Softball',
                'start_date': self.coed_season.start_date.isoformat(),
                'end_date': self.coed_season.end_date.isoformat(),
                'current': 'on',
                'registration_open': 'on',
                'registration_fee': '40.00',
                'max_roster_size': '16',
            },
        )
        self.assertEqual(edit_resp.status_code, 302)
        self.coed_season.refresh_from_db()
        self.assertEqual(self.coed_season.name, 'Fall Co-Ed Softball')

        detail = self.client.get(reverse('season_detail', args=[self.mens_season.id]))
        self.assertEqual(detail.status_code, 200)
        self.assertContains(detail, "Teams &amp; Standings")
        self.assertContains(detail, "Mark Davis")
        self.assertNotContains(detail, "Teams &amp; Rosters")

        self.client.post(reverse('toggle_season_current', args=[self.coed_season.id]))
        self.coed_season.refresh_from_db()
        self.assertFalse(self.coed_season.current)

        self.client.post(reverse('delete_season', args=[self.coed_season.id]))
        self.assertFalse(Season.objects.filter(id=self.coed_season.id).exists())

    def test_gender_division_enforcement_option_a_on_registration_and_invite(self):
        # 1. Blank gender -> redirected to edit_profile (Option A)
        self.client.force_login(self.blank_gender_player)
        r_blank_page = self.client.get(reverse('register_for_season', args=[self.mens_season.id]))
        self.assertContains(r_blank_page, "Update Profile")

        r_blank_post = self.client.post(
            reverse('register_for_season', args=[self.mens_season.id]),
            {'preferred_team': '', 'waiver_agreed': 'on'},
        )
        self.assertRedirects(r_blank_post, reverse('edit_profile'))
        self.assertFalse(SeasonRegistration.objects.filter(season=self.mens_season, player=self.blank_gender_player).exists())

        # 2. Female player blocked from Men's registration & Men's team invite
        self.client.force_login(self.female_player)
        r_wrong = self.client.post(
            reverse('register_for_season', args=[self.mens_season.id]),
            {'preferred_team': '', 'waiver_agreed': 'on'},
        )
        self.assertEqual(r_wrong.status_code, 302)
        self.assertFalse(SeasonRegistration.objects.filter(season=self.mens_season, player=self.female_player).exists())

        r_invite = self.client.post(reverse('join_team_invite', args=[self.mens_team.invite_code]))
        self.assertEqual(r_invite.status_code, 302)
        self.assertFalse(self.mens_team.players.filter(id=self.female_player.id).exists())

        # 3. Male player allowed in Men's league
        self.client.logout()
        self.client.force_login(self.male_player)
        r_ok = self.client.post(
            reverse('register_for_season', args=[self.mens_season.id]),
            {
                'preferred_team': '',
                'skill_level': 'intermediate',
                'preferred_positions_choices': ['PG', 'SG'],
                'notes': 'On call every third Thursday',
                'waiver_agreed': 'on',
            },
        )
        self.assertEqual(r_ok.status_code, 302)
        reg = SeasonRegistration.objects.get(season=self.mens_season, player=self.male_player)
        self.assertTrue(reg.is_free_agent)
        self.assertEqual(reg.skill_level, 'intermediate')
        self.assertEqual(reg.preferred_positions, 'PG, SG')

    def test_registration_form_removes_is_free_agent_checkbox(self):
        form = SeasonRegistrationForm(season=self.coed_season)
        self.assertNotIn('is_free_agent', form.fields)
        self.assertIn('skill_level', form.fields)
        self.assertIn('preferred_positions_choices', form.fields)

    def test_create_announcement_get_and_post_with_next_redirect(self):
        self.client.force_login(self.admin_user)
        resp_get = self.client.get(reverse('create_announcement'))
        self.assertEqual(resp_get.status_code, 200)

        next_url = reverse('season_detail', args=[self.mens_season.id])
        resp_post = self.client.post(
            reverse('create_announcement'),
            {
                'title': 'Rain Delay Notice',
                'category': 'general',
                'content': 'Field 2 is wet today.',
                'league': self.mens_league.id,
                'season': self.mens_season.id,
                'next': next_url,
            },
        )
        self.assertRedirects(resp_post, next_url)
        self.assertTrue(Announcement.objects.filter(title='Rain Delay Notice', season=self.mens_season).exists())

    def test_add_existing_teams_to_season_with_roster_copy(self):
        self.client.force_login(self.admin_user)
        self.mens_team.players.add(self.male_player)
        fall_season = Season.objects.create(
            league=self.mens_league,
            name="Fall Men's",
            start_date=date.today() + timedelta(days=90),
            end_date=date.today() + timedelta(days=150),
            current=False,
        )
        resp = self.client.post(
            reverse('add_existing_teams_to_season', args=[fall_season.id]),
            {'team_ids': [self.mens_team.id], 'copy_rosters': '1'},
        )
        self.assertRedirects(resp, reverse('season_detail', args=[fall_season.id]))
        cloned = Team.objects.filter(season=fall_season, name=self.mens_team.name).first()
        self.assertIsNotNone(cloned)
        self.assertTrue(cloned.players.filter(id=self.male_player.id).exists())
        self.assertTrue(
            SeasonRegistration.objects.filter(season=fall_season, player=self.male_player, preferred_team=cloned).exists()
        )

    def test_add_and_edit_league_venue_with_organization_and_contacts(self):
        self.client.force_login(self.admin_user)
        resp_add = self.client.post(
            reverse('add_league_venue', args=[self.mens_league.id]),
            {
                'name': 'Grace Gym Court A',
                'organization_id': self.church.id,
                'address': '100 Grace Pkwy',
                'contact_name': 'Sam Porter',
                'contact_phone': '555-0101',
                'contact_email': 'gym@grace.org',
                'notes': 'Key in lockbox',
            },
        )
        self.assertRedirects(resp_add, reverse('manage_league_pools', args=[self.mens_league.id]))
        venue = LeagueVenue.objects.get(league=self.mens_league, name='Grace Gym Court A')
        self.assertEqual(venue.organization, self.church)
        self.assertEqual(venue.contact_name, 'Sam Porter')

        resp_edit = self.client.post(
            reverse('edit_league_venue', args=[self.mens_league.id, venue.id]),
            {
                'name': 'Grace Gym Main Court',
                'organization_id': self.church.id,
                'address': '102 Grace Pkwy',
                'contact_name': 'Sam Porter Jr.',
                'contact_phone': '555-0199',
                'contact_email': 'facilities@grace.org',
                'notes': 'Enter via north door',
            },
        )
        self.assertRedirects(resp_edit, reverse('manage_league_pools', args=[self.mens_league.id]))
        venue.refresh_from_db()
        self.assertEqual(venue.name, 'Grace Gym Main Court')
        self.assertEqual(venue.contact_name, 'Sam Porter Jr.')
        self.assertEqual(venue.notes, 'Enter via north door')

    def test_officials_hub_option_b_pool_and_season_expenses(self):
        certified_ref = CustomUser.objects.create_user(
            username="certified_ref",
            email="cref@sportsball.local",
            password="password123",
            first_name="Carl",
            last_name="Whistle",
            role="referee",
        )
        uncertified_ref = CustomUser.objects.create_user(
            username="uncertified_ref",
            email="uref@sportsball.local",
            password="password123",
            first_name="Evan",
            last_name="Other",
            role="referee",
        )
        self.mens_league.master_officials_pool.add(certified_ref)

        self.client.force_login(self.admin_user)
        hub_url = reverse('officials_hub', args=[self.mens_season.id])
        resp_get = self.client.get(hub_url)
        self.assertEqual(resp_get.status_code, 200)
        candidates = list(resp_get.context['candidate_officials'])
        self.assertIn(certified_ref, candidates)
        self.assertNotIn(uncertified_ref, candidates)

        self.client.post(hub_url, {
            'action': 'update_budget',
            'officials_budget': '500.00',
            'official_default_pay': '35.00',
        })
        self.client.post(hub_url, {
            'action': 'add_expense',
            'category': 'equipment',
            'description': 'Case of basketballs',
            'amount': '120.50',
        })
        self.mens_season.refresh_from_db()
        exp = SeasonExpense.objects.get(season=self.mens_season, description='Case of basketballs')
        summary = self.mens_season.get_officials_budget_summary()
        self.assertEqual(summary['allocated'], 120.50)
        self.assertEqual(summary['paid'], 0.00)
        self.assertEqual(summary['remaining'], 379.50)
        self.assertEqual(summary['expenses_allocated'], 120.50)

        self.client.post(hub_url, {'action': 'toggle_expense_paid', 'expense_id': exp.id})
        summary_paid = self.mens_season.get_officials_budget_summary()
        self.assertEqual(summary_paid['paid'], 120.50)

        self.client.post(hub_url, {'action': 'delete_expense', 'expense_id': exp.id})
        self.assertFalse(SeasonExpense.objects.filter(id=exp.id).exists())
        self.assertEqual(self.mens_season.get_officials_budget_summary()['allocated'], 0.00)

    def test_open_teams_excludes_full_teams_and_blocks_overcapacity_assign(self):
        self.mens_season.max_roster_size = 1
        self.mens_season.save(update_fields=['max_roster_size'])
        self.mens_team.players.add(self.male_player)

        open_team = Team.objects.create(
            name="Grace Second Squad",
            league=self.mens_league,
            season=self.mens_season,
            church=self.church,
            captain=self.admin_user,
        )
        p2 = CustomUser.objects.create_user(
            username="extra_male_player",
            email="extramale@sportsball.local",
            password="password123",
            first_name="Sam",
            last_name="Hoops",
            role="player",
            gender="M",
            church=self.church,
        )
        reg = SeasonRegistration.objects.create(
            season=self.mens_season,
            player=p2,
            is_free_agent=True,
            waiver_agreed=True,
        )

        self.client.force_login(self.admin_user)
        resp = self.client.get(reverse('season_detail', args=[self.mens_season.id]))
        self.assertEqual(resp.status_code, 200)
        open_teams = resp.context['open_teams']
        self.assertNotIn(self.mens_team, open_teams)
        self.assertIn(open_team, open_teams)

        # Direct POST attempting to assign into full mens_team must be rejected
        self.client.post(
            reverse('assign_registration', args=[reg.id]),
            {'action': 'approve', 'team_id': self.mens_team.id},
        )
        self.assertFalse(self.mens_team.players.filter(id=p2.id).exists())

    def test_team_dues_synced_to_all_rostered_players(self):
        p2 = CustomUser.objects.create_user(
            username="teammate_dues",
            email="tdues@sportsball.local",
            password="password123",
            first_name="Luke",
            last_name="Pay",
            role="player",
            gender="M",
            church=self.church,
        )
        self.mens_team.players.add(self.male_player, p2)
        reg1 = SeasonRegistration.objects.create(
            season=self.mens_season, player=self.male_player, preferred_team=self.mens_team, dues_paid=False
        )
        reg2 = SeasonRegistration.objects.create(
            season=self.mens_season, player=p2, preferred_team=self.mens_team, dues_paid=False
        )

        self.client.force_login(self.admin_user)
        # Paying 1 of 2 players keeps team unpaid
        self.client.post(reverse('assign_registration', args=[reg1.id]), {'action': 'toggle_dues'})
        self.mens_team.refresh_from_db()
        self.assertFalse(self.mens_team.dues_paid)

        # Paying 2 of 2 players marks team paid automatically
        self.client.post(reverse('assign_registration', args=[reg2.id]), {'action': 'toggle_dues'})
        self.mens_team.refresh_from_db()
        self.assertTrue(self.mens_team.dues_paid)

        # Toggling one player back to unpaid reverts team dues to unpaid
        self.client.post(reverse('assign_registration', args=[reg1.id]), {'action': 'toggle_dues'})
        self.mens_team.refresh_from_db()
        self.assertFalse(self.mens_team.dues_paid)

        # Toggling team dues from standings pays both rostered players
        self.client.post(reverse('toggle_team_dues', args=[self.mens_team.id]))
        self.mens_team.refresh_from_db()
        reg1.refresh_from_db()
        reg2.refresh_from_db()
        self.assertTrue(self.mens_team.dues_paid)
        self.assertTrue(reg1.dues_paid)
        self.assertTrue(reg2.dues_paid)

    def test_scheduler_buffer_weeks_spacing_and_holidays(self):
        from leagues.services.scheduler import compute_buffer_pause_rounds, get_us_holidays_in_range

        # 0 buffers -> none
        self.assertEqual(compute_buffer_pause_rounds(6, 0), (set(), False))
        # 1 buffer default -> before playoffs only
        self.assertEqual(compute_buffer_pause_rounds(6, 1), (set(), True))
        # 1 buffer overridden -> after week 2
        self.assertEqual(compute_buffer_pause_rounds(6, 1, 2), ({2}, False))
        # 2 buffers -> 1 mid-season (after round 3) + 1 before playoffs
        self.assertEqual(compute_buffer_pause_rounds(6, 2), ({3}, True))

        holidays = get_us_holidays_in_range(date(2026, 11, 1), date(2026, 12, 31))
        names = [h['name'] for h in holidays]
        self.assertIn("Thanksgiving Day", names)
        self.assertIn("Christmas Day", names)

    def test_playoff_edit_matchup_and_third_place_toggle(self):
        t2 = Team.objects.create(name="Grace B", league=self.mens_league, season=self.mens_season, church=self.church, captain=self.admin_user)
        t3 = Team.objects.create(name="Grace C", league=self.mens_league, season=self.mens_season, church=self.church, captain=self.admin_user)
        t4 = Team.objects.create(name="Grace D", league=self.mens_league, season=self.mens_season, church=self.church, captain=self.admin_user)

        self.client.force_login(self.admin_user)
        self.client.post(reverse('generate_playoffs', args=[self.mens_season.id]))
        semis = list(self.mens_season.games.filter(game_type='playoff_sf').order_by('id'))
        self.assertEqual(len(semis), 2)

        # Edit semifinal matchup location and teams
        self.client.post(reverse('edit_playoff_game', args=[self.mens_season.id, semis[0].id]), {
            'team1_id': t4.id,
            'team2_id': t2.id,
            'date': '2027-01-10T18:30',
            'location': 'Heritage Court B',
        })
        semis[0].refresh_from_db()
        self.assertEqual(semis[0].team1, t4)
        self.assertEqual(semis[0].location, 'Heritage Court B')

        for g in semis:
            g.team1_score = 50
            g.team2_score = 40
            g.status = 'completed'
            g.save()

        # Advance with Include 3rd Place unchecked -> no consolation created
        self.client.post(reverse('advance_playoffs_to_final', args=[self.mens_season.id]), {
            'include_third_place_present': '1',
        })
        self.assertEqual(self.mens_season.games.filter(game_type='playoff_final').count(), 1)
        self.assertEqual(self.mens_season.games.filter(game_type='consolation').count(), 0)

    def test_disciplinary_edit_reactivate_delete_and_sportsmanship_decision(self):
        from leagues.models import PlayerDisciplinaryRecord

        self.client.force_login(self.admin_user)
        hub_url = reverse('manage_disciplinary_hub', args=[self.mens_league.id])
        self.client.post(hub_url, {
            'action': 'create_disciplinary_record',
            'player_id': self.male_player.id,
            'team_id': self.mens_team.id,
            'penalty_type': 'game_count',
            'games_suspended_total': '2',
            'reason': 'Technical foul',
        })
        rec = PlayerDisciplinaryRecord.objects.get(league=self.mens_league, player=self.male_player)
        self.client.post(hub_url, {
            'action': 'edit_disciplinary_record',
            'record_id': rec.id,
            'team_id': self.mens_team.id,
            'penalty_type': 'game_count',
            'games_suspended_total': '3',
            'reason': 'Updated technical foul',
        })
        rec.refresh_from_db()
        self.assertEqual(rec.games_suspended_total, 3)
        self.assertEqual(rec.reason, 'Updated technical foul')

        # Reinstate then reactivate from history
        self.client.post(reverse('reinstate_disciplinary_penalty', args=[rec.id]))
        rec.refresh_from_db()
        self.assertFalse(rec.is_currently_active())

        self.client.post(hub_url, {'action': 'reactivate_disciplinary_record', 'record_id': rec.id})
        rec.refresh_from_db()
        self.assertTrue(rec.is_currently_active())

        self.client.post(hub_url, {'action': 'delete_disciplinary_record', 'record_id': rec.id})
        self.assertFalse(PlayerDisciplinaryRecord.objects.filter(id=rec.id).exists())

        # Sportsmanship decision override -> excluded
        dash_url = reverse('manage_sportsmanship_dashboard', args=[self.mens_league.id])
        self.client.post(dash_url, {
            'action': 'update_team_standing',
            'team_id': self.mens_team.id,
            'sportsmanship_standing': 'excluded',
            'sportsmanship_review_notes': 'Committee voted not to renew.',
        })
        self.mens_team.refresh_from_db()
        summary = self.mens_team.get_sportsmanship_summary()
        self.assertEqual(summary['status'], 'excluded')
        self.assertEqual(summary['review_notes'], 'Committee voted not to renew.')

    def test_inline_game_detail_lineup_gating_dedup_and_drop_unconfirmed(self):
        from django.utils import timezone
        from leagues.models import Game, GameLineupEntry, GameRSVP

        p2 = CustomUser.objects.create_user(
            username="team1_p2", email="t1p2@sportsball.local", password="password123",
            first_name="Caleb", last_name="Two", role="player", gender="M", church=self.church,
        )
        p3 = CustomUser.objects.create_user(
            username="team2_p1", email="t2p1@sportsball.local", password="password123",
            first_name="Owen", last_name="Opp", role="player", gender="M", church=self.church,
        )
        team2 = Team.objects.create(
            name="Opposition Squad", league=self.mens_league, season=self.mens_season,
            church=self.church, captain=p3,
        )
        self.mens_team.players.add(self.male_player, p2)
        team2.players.add(p3)

        game = Game.objects.create(
            season=self.mens_season, team1=self.mens_team, team2=team2,
            date=timezone.now() + timedelta(days=2), location="Main Gym", status='scheduled',
        )
        game.ensure_lineups_initialized()
        # Inject an accidental duplicate row for self.male_player
        GameLineupEntry.objects.create(
            game=game, team=self.mens_team, player=self.male_player, batting_order=9, is_present=True
        )
        GameRSVP.objects.create(game=game, player=self.male_player, response='no')
        GameRSVP.objects.create(game=game, player=p2, response='yes')

        # Team 1 player sees only Team 1 lineup pre-game; duplicate cleaned; p2 slides up to spot #1
        self.client.force_login(p2)
        detail_url = reverse('game_detail', args=[game.id])
        resp_p2 = self.client.get(detail_url)
        self.assertEqual(resp_p2.status_code, 200)
        self.assertTrue(resp_p2.context['can_view_team1_lineup'])
        self.assertFalse(resp_p2.context['can_view_team2_lineup'])
        self.assertEqual(GameLineupEntry.objects.filter(game=game, team=self.mens_team, player=self.male_player).count(), 1)
        t1_entries = resp_p2.context['team1_lineup']['entries']
        p2_entry = [e for e in t1_entries if e.player_id == p2.id][0]
        self.assertEqual(p2_entry.effective_spot, 1)

        # Commissioner sees both team lineups and can drop_unconfirmed with next redirect + print both
        self.client.force_login(self.admin_user)
        resp_admin = self.client.get(detail_url)
        self.assertTrue(resp_admin.context['can_view_team1_lineup'])
        self.assertTrue(resp_admin.context['can_view_team2_lineup'])

        builder_url = reverse('game_lineup_builder', args=[game.id, self.mens_team.id])
        resp_drop = self.client.post(builder_url, {'action': 'drop_unconfirmed', 'next': detail_url})
        self.assertRedirects(resp_drop, detail_url)

        # Coach/Admin RSVP override during save_lineup
        male_entry = GameLineupEntry.objects.get(game=game, team=self.mens_team, player=self.male_player)
        resp_save = self.client.post(builder_url, {
            'action': 'save_lineup',
            'next': detail_url,
            f'order_{male_entry.id}': '1',
            f'rsvp_{male_entry.id}': 'yes',
            f'present_{male_entry.id}': '1',
            f'position_{male_entry.id}': 'PG',
            f'order_{p2_entry.id}': '2',
            f'rsvp_{p2_entry.id}': 'yes',
            f'present_{p2_entry.id}': '1',
            f'position_{p2_entry.id}': 'SG',
        })
        self.assertRedirects(resp_save, detail_url)
        self.assertEqual(GameRSVP.objects.get(game=game, player=self.male_player).response, 'yes')

        resp_print = self.client.get(reverse('game_lineup_print', args=[game.id, self.mens_team.id]) + '?both=1')
        self.assertEqual(resp_print.status_code, 200)
        self.assertContains(resp_print, self.mens_team.name)
        self.assertContains(resp_print, team2.name)

    def test_min_players_to_play_rsvp_json_and_score_form_team_labels(self):
        import json
        from django.utils import timezone
        from leagues.models import Game, GameLineupEntry
        from leagues.forms import GameScoreForm

        self.coed_league.min_players_to_play = 8
        self.coed_league.save(update_fields=['min_players_to_play'])
        t1 = Team.objects.create(name="Coed Alpha", league=self.coed_league, season=self.coed_season, church=self.church, captain=self.admin_user)
        t2 = Team.objects.create(name="Coed Omega", league=self.coed_league, season=self.coed_season, church=self.church, captain=self.admin_user)
        t1.players.add(self.male_player)
        t2.players.add(self.female_player)
        g = Game.objects.create(season=self.coed_season, team1=t1, team2=t2, date=timezone.now(), location="Field 1", status='scheduled')
        g.ensure_lineups_initialized()
        # With 1 vs 1 (< min_players=8), neither gets automatic out, and both report below_min
        res = g.sync_shorthanded_automatic_outs()
        self.assertFalse(res['team1_penalty'])
        self.assertTrue(res['team1_below_min'])
        self.assertEqual(res['min_players'], 8)
        self.assertEqual(g.lineup_entries.filter(is_automatic_out=True).count(), 0)

        # Record Score form uses team names
        form = GameScoreForm(instance=g)
        self.assertEqual(form.fields['team1_score'].label, "Coed Alpha Score")
        self.assertEqual(form.fields['team2_score'].label, "Coed Omega Score")

        # RSVP endpoint returns team_id and player_id for live JS update
        self.client.force_login(self.male_player)
        resp = self.client.post(
            reverse('game_rsvp', args=[g.id]),
            data=json.dumps({'response': 'no'}),
            content_type='application/json',
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data['team_id'], t1.id)
        self.assertEqual(data['player_id'], self.male_player.id)
