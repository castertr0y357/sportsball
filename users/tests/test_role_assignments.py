from datetime import date, timedelta
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.models import Church
from leagues.models import League, Season, Team, Game
from users.models import CustomUser, UserRoleAssignment


class ScopedRoleAssignmentTests(TestCase):
    def setUp(self):
        today = date.today()
        self.church = Church.objects.create(name="Grace Fellowship", city="Greenville", state="SC")
        self.other_church = Church.objects.create(name="Calvary Baptist", city="Greenville", state="SC")

        self.overall_commish = CustomUser.objects.create_superuser(
            username="overall_commish",
            email="overall@sportsball.local",
            password="password123",
            role="admin",
        )
        self.sb_commish = CustomUser.objects.create_user(
            username="sb_commish",
            email="sb.commish@sportsball.local",
            password="password123",
            role="league_admin",
        )
        self.org_commish = CustomUser.objects.create_user(
            username="org_commish",
            email="org.commish@sportsball.local",
            password="password123",
            role="church_admin",
            church=self.church,
            first_name="Caleb",
            last_name="Brooks",
        )
        self.church.commissioner = self.org_commish
        self.church.save(update_fields=['commissioner'])

        self.player = CustomUser.objects.create_user(
            username="player_one",
            email="player1@sportsball.local",
            password="password123",
            role="player",
            church=self.church,
            first_name="Josh",
            last_name="Peterson",
        )
        self.calvary_player = CustomUser.objects.create_user(
            username="calvary_player",
            email="calvary1@sportsball.local",
            password="password123",
            role="player",
            church=self.other_church,
            first_name="Micah",
            last_name="Thompson",
        )
        self.other_captain = CustomUser.objects.create_user(
            username="other_cap",
            email="cap@sportsball.local",
            password="password123",
            role="player",
            church=self.church,
            first_name="Aaron",
            last_name="Miller",
        )

        # Leagues & Seasons
        self.sb_league = League.objects.create(
            name="Church Softball", sport="softball", description="Softball", admin=self.sb_commish
        )
        self.bb_league = League.objects.create(
            name="Church Basketball", sport="basketball", description="Basketball", admin=self.overall_commish
        )

        self.sb_season = Season.objects.create(
            league=self.sb_league,
            name="Fall Softball 2026",
            start_date=today - timedelta(days=7),
            end_date=today + timedelta(days=30),
            current=True,
        )
        self.bb_season = Season.objects.create(
            league=self.bb_league,
            name="Winter Hoops 2026",
            start_date=today - timedelta(days=7),
            end_date=today + timedelta(days=30),
            current=True,
        )

        # Teams & Games
        self.sb_team = Team.objects.create(
            name="Grace Sluggers", league=self.sb_league, season=self.sb_season, church=self.church, captain=self.other_captain
        )
        self.sb_opp = Team.objects.create(
            name="Calvary Crusaders", league=self.sb_league, season=self.sb_season, church=self.other_church, captain=self.calvary_player
        )
        self.bb_team = Team.objects.create(
            name="Grace Hoops", league=self.bb_league, season=self.bb_season, church=self.church, captain=self.other_captain
        )
        self.bb_opp = Team.objects.create(
            name="Calvary Lions", league=self.bb_league, season=self.bb_season, church=self.other_church, captain=self.calvary_player
        )

        now = timezone.now()
        self.sb_game = Game.objects.create(
            season=self.sb_season, team1=self.sb_team, team2=self.sb_opp, date=now + timedelta(hours=2), location="Field 1"
        )
        self.bb_game = Game.objects.create(
            season=self.bb_season, team1=self.bb_team, team2=self.bb_opp, date=now + timedelta(hours=2), location="Gym A"
        )

    def test_sport_isolation_softball_coach_cannot_access_basketball(self):
        assignment = UserRoleAssignment.objects.create(
            user=self.player,
            role="coach",
            league=self.sb_league,
            season=self.sb_season,
            team=self.sb_team,
            granted_by=self.sb_commish,
        )
        self.assertTrue(assignment.is_currently_valid())
        self.assertTrue(self.player.can_manage_team(self.sb_team))
        self.assertTrue(self.player.can_score_game(self.sb_game))

        # Must NOT have access in Basketball
        self.assertFalse(self.player.can_manage_team(self.bb_team))
        self.assertFalse(self.player.can_score_game(self.bb_game))
        self.assertFalse(self.player.can_manage_league(self.sb_league))

    def test_season_expiration_auto_revokes_coach_permissions(self):
        assignment = UserRoleAssignment.objects.create(
            user=self.player,
            role="coach",
            league=self.sb_league,
            season=self.sb_season,
            team=self.sb_team,
            granted_by=self.sb_commish,
        )
        self.assertTrue(self.player.can_manage_team(self.sb_team))

        # 1. End season via current=False -> auto-revoked
        self.sb_season.current = False
        self.sb_season.save(update_fields=['current'])
        self.assertFalse(assignment.is_currently_valid())
        self.assertFalse(self.player.can_manage_team(self.sb_team))
        self.assertFalse(self.player.can_score_game(self.sb_game))
        self.assertFalse(self.player.can_manage_teams)

        # 2. Restore current=True, but move end_date into the past -> still auto-revoked
        self.sb_season.current = True
        self.sb_season.end_date = date.today() - timedelta(days=1)
        self.sb_season.save(update_fields=['current', 'end_date'])
        self.assertFalse(assignment.is_currently_valid())
        self.assertFalse(self.player.can_manage_team(self.sb_team))

    def test_explicit_expires_at_auto_revokes(self):
        assignment = UserRoleAssignment.objects.create(
            user=self.player,
            role="referee",
            league=self.sb_league,
            expires_at=date.today() - timedelta(days=1),
            granted_by=self.overall_commish,
        )
        self.assertFalse(assignment.is_currently_valid())
        self.assertFalse(self.player.can_score_game(self.sb_game))

    def test_only_commissioners_can_access_role_manager_views(self):
        self.client.force_login(self.player)
        self.assertEqual(self.client.get(reverse('manage_roles')).status_code, 403)
        self.assertEqual(
            self.client.post(reverse('grant_role'), {'user_id': self.player.id, 'role': 'coach'}).status_code,
            403,
        )

        # Coach with scoped assignment ALSO gets 403
        UserRoleAssignment.objects.create(
            user=self.player, role="coach", league=self.sb_league, season=self.sb_season, team=self.sb_team
        )
        self.assertEqual(self.client.get(reverse('manage_roles')).status_code, 403)
        self.assertEqual(
            self.client.post(reverse('grant_role'), {'user_id': self.other_captain.id, 'role': 'coach'}).status_code,
            403,
        )

    def test_hierarchical_sort_and_filtering_on_manage_roles(self):
        self.client.force_login(self.overall_commish)
        resp = self.client.get(reverse('manage_roles'), {'church_id': self.church.id})
        self.assertEqual(resp.status_code, 200)
        rows = resp.context['user_rows']
        emails = [r['user'].email for r in rows]

        # Org commissioner (rank 1) -> Captain (rank 2) -> Player (rank 4)
        self.assertIn(self.org_commish.email, emails)
        self.assertIn(self.other_captain.email, emails)
        self.assertIn(self.player.email, emails)
        self.assertNotIn(self.calvary_player.email, emails)
        self.assertLess(emails.index(self.org_commish.email), emails.index(self.other_captain.email))
        self.assertLess(emails.index(self.other_captain.email), emails.index(self.player.email))

    def test_org_commissioner_delegation_own_org_only(self):
        self.client.force_login(self.org_commish)
        resp = self.client.get(reverse('manage_roles'))
        self.assertEqual(resp.status_code, 200)

        # 1. Can assign Head Coach to a member of their own church on their own church's team (syncs Team.captain)
        ok_resp = self.client.post(reverse('grant_role'), {
            'user_id': self.player.id,
            'role': 'coach',
            'league_id': self.sb_league.id,
            'season_id': self.sb_season.id,
            'team_id': self.sb_team.id,
        })
        self.assertEqual(ok_resp.status_code, 302)
        self.sb_team.refresh_from_db()
        self.assertEqual(self.sb_team.captain_id, self.player.id)

        # 2. Cannot assign to an opposing organization's team
        cross_resp = self.client.post(reverse('grant_role'), {
            'user_id': self.player.id,
            'role': 'coach',
            'league_id': self.sb_league.id,
            'season_id': self.sb_season.id,
            'team_id': self.sb_opp.id,
        })
        self.assertEqual(cross_resp.status_code, 403)

        # 3. Cannot grant league_admin or committee
        esc_resp = self.client.post(reverse('grant_role'), {
            'user_id': self.player.id,
            'role': 'league_admin',
            'league_id': self.sb_league.id,
        })
        self.assertEqual(esc_resp.status_code, 403)

    def test_cross_org_guard_and_duplicate_guard(self):
        self.client.force_login(self.sb_commish)

        # 1. Assigning a Grace player to a Calvary team without allow_cross_org -> 403
        blocked = self.client.post(reverse('grant_role'), {
            'user_id': self.player.id,
            'role': 'coach',
            'league_id': self.sb_league.id,
            'season_id': self.sb_season.id,
            'team_id': self.sb_opp.id,
        })
        self.assertEqual(blocked.status_code, 403)

        # 2. With allow_cross_org='on' -> succeeds
        allowed = self.client.post(reverse('grant_role'), {
            'user_id': self.player.id,
            'role': 'assistant_coach',
            'league_id': self.sb_league.id,
            'season_id': self.sb_season.id,
            'team_id': self.sb_opp.id,
            'allow_cross_org': 'on',
        })
        self.assertEqual(allowed.status_code, 302)
        self.assertEqual(
            UserRoleAssignment.objects.filter(user=self.player, role='assistant_coach', team=self.sb_opp, is_active=True).count(),
            1,
        )

        # 3. Submitting exact same assignment again does not create duplicate
        dup = self.client.post(reverse('grant_role'), {
            'user_id': self.player.id,
            'role': 'assistant_coach',
            'league_id': self.sb_league.id,
            'season_id': self.sb_season.id,
            'team_id': self.sb_opp.id,
            'allow_cross_org': 'on',
        })
        self.assertEqual(dup.status_code, 302)
        self.assertEqual(
            UserRoleAssignment.objects.filter(user=self.player, role='assistant_coach', team=self.sb_opp, is_active=True).count(),
            1,
        )

    def test_overall_commissioner_grant_and_revoke(self):
        self.client.force_login(self.overall_commish)
        resp = self.client.post(reverse('grant_role'), {
            'user_id': self.player.id,
            'role': 'assistant_coach',
            'league_id': self.bb_league.id,
            'season_id': self.bb_season.id,
            'team_id': self.bb_team.id,
        })
        self.assertEqual(resp.status_code, 302)
        assignment = UserRoleAssignment.objects.get(user=self.player, role='assistant_coach', team=self.bb_team)
        self.assertTrue(self.player.can_manage_team(self.bb_team))

        # Revoke it
        revoke_resp = self.client.post(reverse('revoke_role', args=[assignment.id]))
        self.assertEqual(revoke_resp.status_code, 302)
        assignment.refresh_from_db()
        self.assertFalse(assignment.is_active)
        self.assertFalse(self.player.can_manage_team(self.bb_team))

    def test_move_player_between_teams_and_org_guards(self):
        from leagues.models import SeasonRegistration
        sb_team2 = Team.objects.create(
            name="Grace Overcomers", league=self.sb_league, season=self.sb_season, church=self.church, captain=self.other_captain
        )
        self.sb_team.players.add(self.player)

        # 1. Org Commissioner can move player between two teams of their own church
        self.client.force_login(self.org_commish)
        ok_move = self.client.post(reverse('move_player_team'), {
            'user_id': self.player.id,
            'from_team_id': self.sb_team.id,
            'to_team_id': sb_team2.id,
        })
        self.assertEqual(ok_move.status_code, 302)
        self.assertFalse(self.sb_team.players.filter(id=self.player.id).exists())
        self.assertTrue(sb_team2.players.filter(id=self.player.id).exists())
        reg = SeasonRegistration.objects.get(season=self.sb_season, player=self.player)
        self.assertEqual(reg.preferred_team_id, sb_team2.id)

        # 2. Org Commissioner blocked from moving to opposing church's team
        blocked_org = self.client.post(reverse('move_player_team'), {
            'user_id': self.player.id,
            'from_team_id': sb_team2.id,
            'to_team_id': self.sb_opp.id,
        })
        self.assertEqual(blocked_org.status_code, 403)

        # 3. League Commissioner blocked without allow_cross_org, allowed with allow_cross_org='on'
        self.client.force_login(self.sb_commish)
        blocked_commish = self.client.post(reverse('move_player_team'), {
            'user_id': self.player.id,
            'from_team_id': sb_team2.id,
            'to_team_id': self.sb_opp.id,
        })
        self.assertEqual(blocked_commish.status_code, 403)

        allowed_commish = self.client.post(reverse('move_player_team'), {
            'user_id': self.player.id,
            'from_team_id': sb_team2.id,
            'to_team_id': self.sb_opp.id,
            'allow_cross_org': 'on',
        })
        self.assertEqual(allowed_commish.status_code, 302)
        self.assertFalse(sb_team2.players.filter(id=self.player.id).exists())
        self.assertTrue(self.sb_opp.players.filter(id=self.player.id).exists())
