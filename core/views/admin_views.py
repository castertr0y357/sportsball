"""
System diagnostics, telemetry, user management, and automated GFS backup views.
All views are implemented as Class-Based Views restricted to Superusers.
"""

from __future__ import annotations
import os
import json
import platform
import secrets
import string
from datetime import timedelta
import zoneinfo
import django
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.sessions.models import Session
from django.core.mail import EmailMessage
from django.core.paginator import Paginator
from django.db import connection
from django.db.models import Count, Q
from django.http import HttpResponse, JsonResponse, Http404
from django.shortcuts import render, redirect, get_object_or_404
from django.utils import timezone
from django.views.generic import View

from core.models import SystemSetting, BackupConfiguration, BackupRecord, Announcement, Church
from core.services.backup_service import (
    execute_backup,
    restore_backup,
    get_storage_driver,
    determine_gfs_tier,
)
from core.views.mixins import SuperuserRequiredMixin

User = get_user_model()

CANONICAL_ROLE_CHOICES = [
    ('overall_commissioner', 'Overall Commissioner'),
    ('league_commissioner', 'League Commissioner'),
    ('church_commissioner', 'Church Commissioner'),
    ('captain', 'Captain'),
    ('official', 'Official'),
    ('player', 'Player'),
]


def _build_user_role_map() -> dict[str, set[int]]:
    """
    Aggregates canonical roles held by each user across CustomUser.role,
    structural assignments (League.admin, Church.commissioner, Team.captain,
    Team.players, officiating pools/assignments), and active UserRoleAssignment rows.
    """
    from leagues.models.league import League
    from leagues.models.official import GameOfficialAssignment
    from leagues.models.team import Team
    from users.models.roles import UserRoleAssignment

    role_user_ids: dict[str, set[int]] = {
        code: set() for code, _ in CANONICAL_ROLE_CHOICES
    }

    role_user_ids['overall_commissioner'].update(
        User.objects.filter(
            Q(is_superuser=True) | Q(is_staff=True) | Q(role__in=('admin', 'committee'))
        ).values_list('id', flat=True)
    )
    role_user_ids['league_commissioner'].update(
        User.objects.filter(role='league_admin').values_list('id', flat=True)
    )
    role_user_ids['league_commissioner'].update(
        League.objects.exclude(admin_id__isnull=True).values_list('admin_id', flat=True)
    )
    role_user_ids['church_commissioner'].update(
        User.objects.filter(role='church_admin').values_list('id', flat=True)
    )
    role_user_ids['church_commissioner'].update(
        Church.objects.exclude(commissioner_id__isnull=True).values_list('commissioner_id', flat=True)
    )
    role_user_ids['captain'].update(
        User.objects.filter(role='coach').values_list('id', flat=True)
    )
    role_user_ids['captain'].update(
        Team.objects.exclude(captain_id__isnull=True).values_list('captain_id', flat=True)
    )
    role_user_ids['official'].update(
        User.objects.filter(role='referee').values_list('id', flat=True)
    )
    role_user_ids['official'].update(
        GameOfficialAssignment.objects.values_list('official_id', flat=True)
    )
    role_user_ids['official'].update(
        User.objects.filter(officiating_seasons__isnull=False).values_list('id', flat=True)
    )
    role_user_ids['player'].update(
        User.objects.filter(role='player').values_list('id', flat=True)
    )
    role_user_ids['player'].update(
        User.objects.filter(teams__isnull=False).values_list('id', flat=True)
    )

    assignment_map = {
        'committee': 'overall_commissioner',
        'league_admin': 'league_commissioner',
        'church_admin': 'church_commissioner',
        'coach': 'captain',
        'assistant_coach': 'captain',
        'referee': 'official',
        'scorekeeper': 'official',
        'player': 'player',
    }
    for assign_role, uid in UserRoleAssignment.active_queryset().values_list('role', 'user_id'):
        canonical = assignment_map.get(assign_role)
        if canonical:
            role_user_ids[canonical].add(uid)

    return role_user_ids


def _get_dir_size(path: str) -> int:
    """Calculates total size of a directory in bytes."""
    total = 0
    if not os.path.exists(path):
        return 0
    for root, dirs, files in os.walk(path):
        for f in files:
            fp = os.path.join(root, f)
            try:
                total += os.path.getsize(fp)
            except OSError:
                pass
    return total


def _get_database_size() -> int:
    """Estimates database file or relation size in bytes."""
    db_engine = settings.DATABASES['default'].get('ENGINE', '')
    if 'sqlite3' in db_engine:
        db_path = str(settings.DATABASES['default'].get('NAME', ''))
        if os.path.exists(db_path):
            return os.path.getsize(db_path)
        return 0
    elif 'postgresql' in db_engine:
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_database_size(current_database());")
                row = cursor.fetchone()
                return row[0] if row else 0
        except Exception:
            return 0
    return 0


class SystemAdminDashboardView(SuperuserRequiredMixin, View):
    """Platform health, telemetry, diagnostics, and quick toggles."""

    def get(self, request):
        from leagues.models import League, Season, Game

        setting = SystemSetting.get_settings()
        config = BackupConfiguration.get_config()

        db_size = _get_database_size()
        media_dir = str(settings.MEDIA_ROOT) if hasattr(settings, 'MEDIA_ROOT') else os.path.join(str(settings.BASE_DIR), 'media')
        media_size = _get_dir_size(media_dir)
        backup_dir = os.path.join(str(settings.BASE_DIR), config.local_path or 'backups')
        backup_size = _get_dir_size(backup_dir)

        db_size_mb = round(db_size / (1024 * 1024), 2)
        media_size_mb = round(media_size / (1024 * 1024), 2)
        backup_size_mb = round(backup_size / (1024 * 1024), 2)

        db_engine_str = str(settings.DATABASES['default'].get('ENGINE', '')).lower()
        db_engine_label = 'PostgreSQL' if 'postgresql' in db_engine_str else 'SQLite'
        storages = getattr(settings, 'STORAGES', {})
        storage_backend_str = str(storages.get('default', {}).get('BACKEND', '')).lower()
        storage_backend_label = 'S3 / Cloud' if 's3' in storage_backend_str else 'Local Filesystem'

        active_sessions_count = Session.objects.filter(expire_date__gte=timezone.now()).count()
        total_users = User.objects.count()
        active_users = User.objects.filter(is_active=True).count()
        inactive_users = total_users - active_users

        recent_backups = BackupRecord.objects.all().order_by('-created_at')[:5]
        backup_stale = not BackupRecord.objects.filter(
            status='SUCCESS',
            created_at__gte=timezone.now() - timedelta(hours=24),
        ).exists()

        context = {
            'setting': setting,
            'config': config,
            'db_size': db_size,
            'media_size': media_size,
            'backup_size': backup_size,
            'db_size_mb': f"{db_size_mb:.2f}",
            'media_size_mb': f"{media_size_mb:.2f}",
            'backup_size_mb': f"{backup_size_mb:.2f}",
            'python_version': platform.python_version(),
            'django_version': django.get_version(),
            'db_engine_label': db_engine_label,
            'storage_backend_label': storage_backend_label,
            'debug_mode': bool(settings.DEBUG),
            'timezone_name': setting.default_timezone or getattr(settings, 'TIME_ZONE', 'UTC'),
            'active_leagues_count': League.objects.filter(is_active=True, is_practice=False).count(),
            'active_seasons_count': Season.objects.filter(current=True, league__is_practice=False).count(),
            'games_scheduled_count': Game.objects.filter(status__in=['scheduled', 'in_progress'], is_practice=False).count(),
            'games_completed_count': Game.objects.filter(status='completed', is_practice=False).count(),
            'open_disputes_count': Game.objects.filter(
                Q(status='disputed') | Q(played_under_protest=True, protest_resolved=False)
            ).count(),
            'unsigned_waivers_count': User.objects.filter(is_active=True, waiver_signed=False).count(),
            'active_sessions_count': active_sessions_count,
            'total_users': total_users,
            'active_users': active_users,
            'inactive_users': inactive_users,
            'recent_backups': recent_backups,
            'backup_stale': backup_stale,
            'current_time': timezone.now(),
        }
        return render(request, 'admin/system_dashboard.html', context)


class SystemAdminBackupsView(SuperuserRequiredMixin, View):
    """Manage automated schedules, cloud credentials, and snapshot repository."""

    def get(self, request):
        config = BackupConfiguration.get_config()
        backups = BackupRecord.objects.all().order_by('-created_at')

        tier_filter = request.GET.get('tier')
        if tier_filter:
            backups = backups.filter(tier=tier_filter)

        total_backups_count = BackupRecord.objects.count()
        total_backups_size = sum(b.file_size for b in BackupRecord.objects.all())

        paginator = Paginator(backups, 20)
        page_number = request.GET.get('page')
        page_obj = paginator.get_page(page_number)

        context = {
            'config': config,
            'backups': backups,
            'page_obj': page_obj,
            'total_backups_count': total_backups_count,
            'total_backups_size': total_backups_size,
            'selected_tier': tier_filter or '',
        }
        return render(request, 'admin/backups.html', context)

    def post(self, request):
        config = BackupConfiguration.get_config()
        config.is_enabled = request.POST.get('is_enabled') == 'on'
        config.backup_time = request.POST.get('backup_time', '02:00').strip()
        config.weekly_day = int(request.POST.get('weekly_day', 6))
        config.monthly_day = int(request.POST.get('monthly_day', 1))

        config.keep_daily = int(request.POST.get('keep_daily', 7))
        config.keep_weekly = int(request.POST.get('keep_weekly', 4))
        config.keep_monthly = int(request.POST.get('keep_monthly', 3))
        config.preserve_config_on_restore = request.POST.get('preserve_config_on_restore') == 'on'

        config.storage_type = request.POST.get('storage_type', 'LOCAL')
        config.local_path = request.POST.get('local_path', 'backups').strip()

        config.s3_endpoint_url = request.POST.get('s3_endpoint_url', '').strip() or None
        config.s3_bucket = request.POST.get('s3_bucket', '').strip()
        config.s3_region = request.POST.get('s3_region', 'us-east-1').strip()
        config.s3_access_key = request.POST.get('s3_access_key', '').strip()
        s3_sec = request.POST.get('s3_secret_key', '').strip()
        if s3_sec:
            config.s3_secret_key = s3_sec
        config.s3_prefix = request.POST.get('s3_prefix', 'sportsball/').strip()

        config.cifs_server = request.POST.get('cifs_server', '').strip()
        config.cifs_share = request.POST.get('cifs_share', '').strip()
        config.cifs_subpath = request.POST.get('cifs_subpath', '').strip()
        config.cifs_username = request.POST.get('cifs_username', '').strip()
        cifs_pwd = request.POST.get('cifs_password', '').strip()
        if cifs_pwd:
            config.cifs_password = cifs_pwd
        config.cifs_domain = request.POST.get('cifs_domain', '').strip()

        config.nfs_server = request.POST.get('nfs_server', '').strip()
        config.nfs_export = request.POST.get('nfs_export', '').strip()
        config.nfs_subpath = request.POST.get('nfs_subpath', '').strip()

        enc_pass = request.POST.get('encryption_passphrase', '').strip()
        if enc_pass:
            config.encryption_passphrase = enc_pass
        elif 'clear_encryption' in request.POST:
            config.encryption_passphrase = ''

        config.webhook_url = request.POST.get('webhook_url', '').strip()
        config.save()
        messages.success(request, "Backup configuration saved successfully.")
        return redirect('system_admin_backups')


class BackupManualTriggerView(SuperuserRequiredMixin, View):
    """Executes an immediate manual backup snapshot (configured target, direct download, or custom local path)."""

    def post(self, request):
        config = BackupConfiguration.get_config()
        destination = (request.POST.get('destination') or 'configured').strip()
        custom_local_path = (request.POST.get('custom_local_path') or '').strip()

        orig_storage = config.storage_type
        orig_path = config.local_path
        swapped = False
        try:
            if destination == 'custom_local':
                if not custom_local_path:
                    messages.error(request, "Please enter a local directory path for the custom snapshot.")
                    return redirect('system_admin_backups')
                config.storage_type = 'LOCAL'
                config.local_path = custom_local_path
                swapped = True

            rec = execute_backup(tier='MANUAL', config=config)

            if destination == 'download':
                driver = get_storage_driver(config)
                data = driver.retrieve_file(rec.filename)
                response = HttpResponse(data, content_type='application/octet-stream')
                response['Content-Disposition'] = f'attachment; filename="{rec.filename}"'
                return response

            messages.success(
                request,
                f"Manual backup created successfully: {rec.filename} ({round(rec.file_size / 1024, 1)} KB)"
            )
        except Exception as e:
            messages.error(request, f"Backup creation failed: {e}")
        finally:
            if swapped:
                config.storage_type = orig_storage
                config.local_path = orig_path
                config.save(update_fields=['storage_type', 'local_path'])
        return redirect('system_admin_backups')


class BackupTestConnectionApiView(SuperuserRequiredMixin, View):
    """Tests connectivity to the active or requested backup storage target."""

    def post(self, request):
        config = BackupConfiguration.get_config()
        storage_type = request.POST.get('storage_type', config.storage_type)
        
        test_config = BackupConfiguration(
            storage_type=storage_type,
            local_path=request.POST.get('local_path', config.local_path),
            s3_endpoint_url=request.POST.get('s3_endpoint_url', config.s3_endpoint_url),
            s3_bucket=request.POST.get('s3_bucket', config.s3_bucket),
            s3_region=request.POST.get('s3_region', config.s3_region),
            s3_access_key=request.POST.get('s3_access_key', config.s3_access_key),
            s3_secret_key=request.POST.get('s3_secret_key', config.s3_secret_key),
            s3_prefix=request.POST.get('s3_prefix', config.s3_prefix),
            cifs_server=request.POST.get('cifs_server', config.cifs_server),
            cifs_share=request.POST.get('cifs_share', config.cifs_share),
            cifs_subpath=request.POST.get('cifs_subpath', config.cifs_subpath),
            cifs_username=request.POST.get('cifs_username', config.cifs_username),
            cifs_password=request.POST.get('cifs_password', config.cifs_password),
            cifs_domain=request.POST.get('cifs_domain', config.cifs_domain),
            nfs_server=request.POST.get('nfs_server', config.nfs_server),
            nfs_export=request.POST.get('nfs_export', config.nfs_export),
            nfs_subpath=request.POST.get('nfs_subpath', config.nfs_subpath),
        )
        driver = get_storage_driver(test_config)
        success, msg = driver.test_connection()
        return JsonResponse({'success': success, 'message': msg})


class DownloadBackupView(SuperuserRequiredMixin, View):
    """Streams backup snapshot archive to the administrator's browser."""

    def get(self, request, backup_uuid):
        rec = get_object_or_404(BackupRecord, uuid=backup_uuid)
        config = BackupConfiguration.get_config()

        orig_storage = config.storage_type
        config.storage_type = rec.storage_type
        driver = get_storage_driver(config)
        config.storage_type = orig_storage

        try:
            data = driver.retrieve_file(rec.filename)
        except Exception as e:
            messages.error(request, f"Unable to read file from storage: {e}")
            return redirect('system_admin_backups')

        response = HttpResponse(data, content_type='application/octet-stream')
        response['Content-Disposition'] = f'attachment; filename="{rec.filename}"'
        return response


class RestoreBackupView(SuperuserRequiredMixin, View):
    """Executes database restoration from an existing BackupRecord."""

    def post(self, request, backup_uuid):
        rec = get_object_or_404(BackupRecord, uuid=backup_uuid)
        passphrase = request.POST.get('passphrase', '').strip()

        try:
            restore_backup(rec, passphrase=passphrase)
            messages.success(request, f"Platform database successfully restored from snapshot '{rec.filename}'.")
        except Exception as e:
            messages.error(request, f"Database restoration failed: {e}")

        return redirect('system_admin_backups')


class DeleteBackupView(SuperuserRequiredMixin, View):
    """Deletes backup file from storage and removes its catalog record."""

    def post(self, request, backup_uuid):
        rec = get_object_or_404(BackupRecord, uuid=backup_uuid)
        config = BackupConfiguration.get_config()

        orig_storage = config.storage_type
        config.storage_type = rec.storage_type
        driver = get_storage_driver(config)
        config.storage_type = orig_storage

        try:
            driver.delete_file(rec.filename)
        except Exception as e:
            messages.warning(request, f"File deletion from storage reported: {e}")

        rec.delete()
        messages.success(request, f"Backup snapshot '{rec.filename}' removed.")
        return redirect('system_admin_backups')


class SystemAdminUsersView(SuperuserRequiredMixin, View):
    """User roster, account search, activation status, and password resets."""

    def get(self, request):
        query = request.GET.get('q', '').strip()
        role_filter = request.GET.get('role', '').strip()
        status_filter = request.GET.get('status', '').strip()
        users_qs = User.objects.select_related('church').order_by('-date_joined')
        role_user_ids = _build_user_role_map()

        if query:
            users_qs = users_qs.filter(
                Q(username__icontains=query) |
                Q(email__icontains=query) |
                Q(first_name__icontains=query) |
                Q(last_name__icontains=query)
            )
        if role_filter in role_user_ids:
            users_qs = users_qs.filter(id__in=role_user_ids[role_filter])
        if status_filter == 'active':
            users_qs = users_qs.filter(is_active=True)
        elif status_filter == 'inactive':
            users_qs = users_qs.filter(is_active=False)

        role_breakdown = [
            {
                'code': code,
                'label': label,
                'count': len(role_user_ids[code]),
            }
            for code, label in CANONICAL_ROLE_CHOICES
        ]

        paginator = Paginator(users_qs, 30)
        page_number = request.GET.get('page')
        page_obj = paginator.get_page(page_number)

        for u in page_obj:
            badges = [
                {'code': code, 'label': label}
                for code, label in CANONICAL_ROLE_CHOICES
                if u.id in role_user_ids[code]
            ]
            u.role_badges = badges or [{'code': 'player', 'label': 'Player'}]

        context = {
            'page_obj': page_obj,
            'query': query,
            'role_filter': role_filter,
            'status_filter': status_filter,
            'roles': CANONICAL_ROLE_CHOICES,
            'churches': Church.objects.all().order_by('name'),
            'role_breakdown': role_breakdown,
            'all_users_count': User.objects.count(),
            'total_count': paginator.count,
        }
        return render(request, 'admin/users.html', context)


class AdminCreateUserView(SuperuserRequiredMixin, View):
    """Creates a member or staff account on behalf of someone who has not self-registered."""

    def post(self, request):
        first_name = (request.POST.get('first_name') or '').strip()
        last_name = (request.POST.get('last_name') or '').strip()
        email = (request.POST.get('email') or '').strip()
        church_id = (request.POST.get('church_id') or '').strip()
        username = (request.POST.get('username') or '').strip()
        password = (request.POST.get('password') or '').strip()

        if not (first_name or last_name or username):
            messages.error(request, "Please provide a first/last name or username for the new account.")
            return redirect('system_admin_users')

        if not username:
            raw_base = ''.join(
                ch if ch.isalnum() else '_'
                for ch in f"{first_name}_{last_name}".strip().lower()
            ).strip('_') or 'member'
            base = raw_base[:24]
            candidate = base
            suffix = 1
            while User.objects.filter(username=candidate).exists():
                candidate = f"{base[:20]}_{suffix}"
                suffix += 1
            username = candidate
        elif User.objects.filter(username=username).exists():
            messages.error(request, f"Username '{username}' is already taken.")
            return redirect('system_admin_users')

        generated_pwd = False
        if not password:
            chars = string.ascii_letters + string.digits + '!@#$%'
            password = ''.join(secrets.choice(chars) for _ in range(12))
            generated_pwd = True

        church = Church.objects.filter(id=int(church_id)).first() if church_id.isdigit() else None
        new_user = User.objects.create_user(
            username=username,
            email=email,
            password=password,
            first_name=first_name,
            last_name=last_name,
            role='player',
            church=church,
        )
        if generated_pwd:
            messages.success(
                request,
                f"Account created for {new_user.display_name} (@{new_user.username}). Temporary password: {password}"
            )
        else:
            messages.success(
                request,
                f"Account created for {new_user.display_name} (@{new_user.username})."
            )
        return redirect('system_admin_users')


class AdminEditUserView(SuperuserRequiredMixin, View):
    """Updates an existing user's profile info, home church, and active status."""

    def post(self, request, user_id: int):
        target_user = get_object_or_404(User, id=user_id)
        target_user.first_name = (request.POST.get('first_name') or '').strip()
        target_user.last_name = (request.POST.get('last_name') or '').strip()
        target_user.email = (request.POST.get('email') or '').strip()

        church_id = (request.POST.get('church_id') or '').strip()
        target_user.church = Church.objects.filter(id=int(church_id)).first() if church_id.isdigit() else None

        wants_active = request.POST.get('is_active') == 'on'
        if target_user == request.user and not wants_active:
            messages.warning(request, "Saved details, but you cannot deactivate your own administrative account.")
        else:
            target_user.is_active = wants_active

        target_user.save()
        messages.success(request, f"Updated account details for {target_user.display_name}.")
        return redirect('system_admin_users')


class AdminDeleteUserView(SuperuserRequiredMixin, View):
    """Deletes a user account (blocking self-deletion)."""

    def post(self, request, user_id: int):
        target_user = get_object_or_404(User, id=user_id)
        if target_user == request.user:
            messages.error(request, "You cannot delete your own administrative account.")
            return redirect('system_admin_users')

        label = f"{target_user.display_name} (@{target_user.username})"
        target_user.delete()
        messages.success(request, f"Deleted account {label}.")
        return redirect('system_admin_users')


class AdminResetUserPasswordView(SuperuserRequiredMixin, View):
    """Generates a temporary secure password for user."""

    def post(self, request, user_id: int):
        target_user = get_object_or_404(User, id=user_id)
        chars = string.ascii_letters + string.digits + '!@#$%'
        new_pwd = ''.join(secrets.choice(chars) for _ in range(12))
        target_user.set_password(new_pwd)
        target_user.save()
        messages.success(
            request,
            f"Password reset for {target_user.username}. Temporary password: {new_pwd}"
        )
        return redirect('system_admin_users')


class AdminToggleUserActiveView(SuperuserRequiredMixin, View):
    """Enables or disables a user account."""

    def post(self, request, user_id: int):
        target_user = get_object_or_404(User, id=user_id)
        if target_user == request.user:
            messages.error(request, "You cannot deactivate your own administrative account.")
            return redirect('system_admin_users')

        target_user.is_active = not target_user.is_active
        target_user.save(update_fields=['is_active'])
        status_str = "activated" if target_user.is_active else "deactivated"
        messages.success(request, f"Account {target_user.username} has been {status_str}.")
        return redirect('system_admin_users')


class AdminToggleMaintenanceModeView(SuperuserRequiredMixin, View):
    """Toggles global maintenance mode."""

    def post(self, request):
        setting = SystemSetting.get_settings()
        setting.maintenance_mode = not setting.maintenance_mode
        setting.save(update_fields=['maintenance_mode'])
        state_str = "ENABLED" if setting.maintenance_mode else "DISABLED"
        messages.success(request, f"Maintenance mode is now {state_str}.")
        return redirect('system_admin_dashboard')


class AdminUpdateEmergencyBannerView(SuperuserRequiredMixin, View):
    """Updates top alert banner text and active status."""

    def post(self, request):
        setting = SystemSetting.get_settings()
        setting.banner_active = request.POST.get('banner_active') == 'on'
        setting.banner_message = request.POST.get('banner_message', '').strip()
        setting.banner_link = request.POST.get('banner_link', '').strip()
        setting.save(update_fields=['banner_active', 'banner_message', 'banner_link'])
        messages.success(request, "Emergency alert banner updated.")
        return redirect('system_admin_dashboard')


COMMON_TIMEZONES = [
    'America/New_York',
    'America/Chicago',
    'America/Denver',
    'America/Phoenix',
    'America/Los_Angeles',
    'America/Anchorage',
    'Pacific/Honolulu',
    'America/Toronto',
    'America/Vancouver',
    'Europe/London',
    'UTC',
]


class SystemAdminSettingsView(SuperuserRequiredMixin, View):
    """Dedicated server-wide configuration console for branding, timezone, policies, and outbound email."""

    def get(self, request):
        setting = SystemSetting.get_settings()
        tz_choices = list(COMMON_TIMEZONES)
        if setting.default_timezone and setting.default_timezone not in tz_choices:
            tz_choices.insert(0, setting.default_timezone)
        return render(request, 'admin/server_settings.html', {
            'setting': setting,
            'email_providers': SystemSetting.EMAIL_PROVIDER_CHOICES,
            'timezone_choices': tz_choices,
        })

    def post(self, request):
        setting = SystemSetting.get_settings()
        setting.site_name = (request.POST.get('site_name') or '').strip() or 'SportsBall'
        setting.support_email = (request.POST.get('support_email') or '').strip()

        tz_val = (request.POST.get('default_timezone') or '').strip()
        if tz_val:
            try:
                zoneinfo.ZoneInfo(tz_val)
                setting.default_timezone = tz_val
            except Exception:
                messages.warning(request, f"Ignored invalid timezone '{tz_val}'.")

        setting.allow_public_registration = request.POST.get('allow_public_registration') == 'on'
        try:
            hours = int(request.POST.get('dispute_window_hours', setting.dispute_window_hours))
            setting.dispute_window_hours = max(1, min(720, hours))
        except (ValueError, TypeError):
            pass

        maint_msg = (request.POST.get('maintenance_message') or '').strip()
        if maint_msg:
            setting.maintenance_message = maint_msg
        setting.global_webhook_url = (request.POST.get('global_webhook_url') or '').strip()

        provider = (request.POST.get('email_provider') or 'disabled').strip()
        if provider in {c[0] for c in SystemSetting.EMAIL_PROVIDER_CHOICES}:
            setting.email_provider = provider

        if provider == 'gmail':
            setting.smtp_host = 'smtp.gmail.com'
            setting.smtp_port = 587
            setting.smtp_use_tls = True
        else:
            setting.smtp_host = (request.POST.get('smtp_host') or '').strip()
            try:
                port = int(request.POST.get('smtp_port') or 587)
                setting.smtp_port = max(1, min(65535, port))
            except (ValueError, TypeError):
                setting.smtp_port = 587
            setting.smtp_use_tls = request.POST.get('smtp_use_tls') == 'on'

        setting.smtp_username = (request.POST.get('smtp_username') or '').strip()
        new_pwd = (request.POST.get('smtp_password') or '').strip()
        if new_pwd:
            setting.smtp_password = new_pwd
        elif request.POST.get('clear_smtp_password') == 'on':
            setting.smtp_password = ''
        setting.default_from_email = (request.POST.get('default_from_email') or '').strip()

        setting.save()
        messages.success(request, "Server settings saved successfully.")
        return redirect('system_admin_settings')


class AdminSendTestEmailView(SuperuserRequiredMixin, View):
    """Sends a verification test email using the configured Google/Gmail or custom SMTP settings."""

    def post(self, request):
        setting = SystemSetting.get_settings()
        recipient = (request.POST.get('test_recipient') or request.user.email or setting.support_email).strip()
        if not recipient:
            messages.error(request, "Please enter a recipient email address to send a test email.")
            return redirect('system_admin_settings')

        from_addr = setting.default_from_email or setting.smtp_username or f"noreply@{request.get_host().split(':')[0]}"
        try:
            conn = setting.get_email_connection()
            msg = EmailMessage(
                subject=f"[{setting.site_name}] Server Email Configuration Test",
                body=(
                    f"This is a test message from {setting.site_name} "
                    f"({setting.get_email_provider_display()}).\n\n"
                    f"Outbound email is working properly."
                ),
                from_email=from_addr,
                to=[recipient],
                connection=conn,
            )
            msg.send(fail_silently=False)
            messages.success(request, f"✓ Test email sent successfully to {recipient}.")
        except Exception as e:
            messages.error(request, f"Test email failed: {e}")
        return redirect('system_admin_settings')
