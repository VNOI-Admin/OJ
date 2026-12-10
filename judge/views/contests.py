import json
import os
import re
from calendar import Calendar, SUNDAY
from collections import defaultdict, namedtuple
from datetime import date, datetime, time, timedelta
from functools import partial
from operator import attrgetter, itemgetter

from django import forms
from django.conf import settings
from django.contrib.auth.context_processors import PermWrapper
from django.contrib.auth.mixins import LoginRequiredMixin, PermissionRequiredMixin
from django.core.cache import cache
from django.core.exceptions import ImproperlyConfigured, ObjectDoesNotExist, PermissionDenied
from django.db import IntegrityError, transaction
from django.db.models import BooleanField, Case, Count, F, FloatField, IntegerField, Max, Min, OuterRef, Q, Subquery, \
    Sum, Value, When
from django.db.models.expressions import CombinedExpression
from django.db.models.functions import Coalesce
from django.http import Http404, HttpResponse, HttpResponseForbidden, HttpResponseRedirect, JsonResponse
from django.shortcuts import redirect, render
from django.template.defaultfilters import date as date_filter, floatformat
from django.template.loader import get_template
from django.urls import reverse
from django.utils import timezone, translation
from django.utils.functional import cached_property
from django.utils.html import _json_script_escapes, escape, format_html
from django.utils.safestring import mark_safe
from django.utils.timezone import make_aware
from django.utils.translation import gettext as _, gettext_lazy
from django.views.generic import FormView, ListView, TemplateView, View
from django.views.generic.detail import DetailView, SingleObjectMixin
from django.views.generic.edit import CreateView, UpdateView
from django.views.generic.list import BaseListView
from icalendar import Calendar as ICalendar, Event
from lxml import etree
from reversion import revisions


from judge.comments import CommentedDetailView
from judge.contest_format import ICPCContestFormat
from judge.forms import ContestAnnouncementForm, ContestCloneForm, ContestDownloadDataForm, ContestForm, \
    ProposeContestProblemFormSet
from judge.management.commands.export_event_feed import build_event_feed
from judge.management.commands.export_icpc_result import write_icpc_result
from judge.models import Contest, ContestAnnouncement, ContestMoss, ContestParticipation, ContestProblem, \
    ContestSubmission, ContestTag, Language, Organization, Problem, ProblemClarification, Profile, Solution, Submission
from judge.ratings import RATING_CLASS, RATING_LEVELS, RATING_VALUES
from judge.tasks import on_new_contest, prepare_contest_data, rescore_contest, rescore_problem, run_moss
from judge.utils.celery import redirect_to_task_status, task_status_by_id, task_status_url_by_id
from judge.utils.cms import parse_csv_ranking
from judge.utils.infinite_paginator import InfinitePaginationMixin
from judge.utils.opengraph import generate_opengraph
from judge.utils.problems import _get_result_data, user_attempted_ids, user_completed_ids
from judge.utils.raw_sql import use_straight_join
from judge.utils.stats import get_bar_chart, get_pie_chart, get_stacked_bar_chart
from judge.utils.views import SingleObjectFormView, TitleMixin, \
    add_file_response, generic_message, paginate_query_context
from judge.views.submission import submission_related

__all__ = ['ContestList', 'ContestDetail', 'ContestRanking', 'ContestJoin', 'ContestLeave', 'ContestCalendar',
           'ContestClone', 'ContestStats', 'ContestMossView', 'ContestMossDelete',
           'ContestBalloons', 'ContestParticipationList', 'ContestParticipationDisqualify',
           'ContestProblemMakePublic', 'ContestProblemSetSource']


def _find_contest(request, key, private_check=True):
    try:
        contest = Contest.objects.get(key=key)
        if private_check and not contest.is_accessible_by(request.user):
            raise ObjectDoesNotExist()
    except ObjectDoesNotExist:
        return generic_message(request, _('No such contest'),
                               _('Could not find a contest with the key "%s".') % key, status=404), False
    return contest, True


class ContestListMixin(object):
    hide_private_contests = False

    def get_queryset(self):
        if self.hide_private_contests is not None:
            if 'hide_private_contests' in self.request.GET:
                self.hide_private_contests = self.request.session['hide_private_contests'] \
                                           = self.request.GET.get('hide_private_contests').lower() == 'true'
            else:
                self.hide_private_contests = self.request.session.get('hide_private_contests', False)

        queryset = Contest.get_visible_contests(self.request.user)
        if self.hide_private_contests:
            queryset = queryset.filter(is_organization_private=False)

        return queryset

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['hide_private_contests'] = self.hide_private_contests
        return context


class ContestList(InfinitePaginationMixin, TitleMixin, ContestListMixin, ListView):
    model = Contest
    paginate_by = 20
    template_name = 'contest/list.html'
    title = gettext_lazy('Contests')
    context_object_name = 'past_contests'

    @cached_property
    def _now(self):
        return timezone.now()

    def _get_queryset(self):
        return super().get_queryset().prefetch_related('tags', 'organization', 'authors', 'curators', 'testers')

    def get_queryset(self):
        self.search_query = None
        tag = self.request.GET.get('tag', '')
        self.selected_tag = int(tag) if tag.isdigit() else None
        query_set = self._get_queryset().order_by('-end_time', '-key').filter(end_time__lt=self._now)
        if self.selected_tag:
            query_set = query_set.filter(tags__id=self.selected_tag)
        if 'search' in self.request.GET:
            self.search_query = search_query = ' '.join(self.request.GET.getlist('search')).strip()
            if search_query:
                query_set = query_set.filter(Q(key__icontains=search_query) | Q(name__icontains=search_query))
        return query_set

    def get_paginator(self, queryset, per_page, orphans=0, allow_empty_first_page=True, **kwargs):
        return super().get_paginator(queryset, per_page, orphans, allow_empty_first_page,
                                     count=self.get_queryset().values('id').count(), **kwargs)

    def get_context_data(self, **kwargs):
        context = super(ContestList, self).get_context_data(**kwargs)
        present, active, future = [], [], []
        finished = set()
        for contest in self._get_queryset().exclude(end_time__lt=self._now):
            if contest.start_time > self._now:
                future.append(contest)
            else:
                present.append(contest)

        if self.request.user.is_authenticated:
            for participation in ContestParticipation.objects.filter(virtual=0, user=self.request.profile,
                                                                     contest_id__in=present) \
                    .select_related('contest') \
                    .prefetch_related('contest__authors', 'contest__curators', 'contest__testers') \
                    .annotate(key=F('contest__key')):
                if participation.ended:
                    finished.add(participation.contest.key)
                else:
                    active.append(participation)
                    present.remove(participation.contest)

        active.sort(key=attrgetter('end_time', 'key'))
        present.sort(key=attrgetter('end_time', 'key'))
        future.sort(key=attrgetter('start_time'))
        context['active_participations'] = active
        context['current_contests'] = present
        context['future_contests'] = future
        context['finished_contests'] = finished
        context['now'] = self._now
        context['first_page_href'] = '.'
        context['page_suffix'] = '#past-contests'
        context['search_query'] = self.search_query
        context['selected_tag'] = self.selected_tag
        context['contest_tags'] = ContestTag.objects.order_by('name')
        context.update(paginate_query_context(self.request))
        return context


class PrivateContestError(PermissionDenied):
    def __init__(self, name, is_private, is_organization_private, org):
        self.name = name
        self.is_private = is_private
        self.is_organization_private = is_organization_private
        self.org = org


class ContestMixin(object):
    context_object_name = 'contest'
    model = Contest
    slug_field = 'key'
    slug_url_kwarg = 'contest'

    @cached_property
    def is_in_contest(self):
        return self.object.is_in_contest(self.request.user)

    @cached_property
    def is_editor(self):
        if not self.request.user.is_authenticated:
            return False
        return self.request.profile.id in self.object.editor_ids

    @cached_property
    def is_tester(self):
        if not self.request.user.is_authenticated:
            return False
        return self.request.profile.id in self.object.tester_ids

    @cached_property
    def can_edit(self):
        return self.object.is_editable_by(self.request.user)

    @cached_property
    def can_see_hidden_limits(self):
        return self.is_editor or self.object.is_editable_by(self.request.user)

    @cached_property
    def show_time_limit(self):
        return not self.object.hide_time_limit or self.can_see_hidden_limits

    @cached_property
    def show_memory_limit(self):
        return not self.object.hide_memory_limit or self.can_see_hidden_limits

    @cached_property
    def can_view_all_problems(self):
        return self.is_in_contest or self.is_editor or self.is_tester or self.request.user.is_superuser or \
            not Problem.objects.filter(contests__contest=self.object, is_public=False).exists()

    def get_context_data(self, **kwargs):
        context = super(ContestMixin, self).get_context_data(**kwargs)
        context['show_time_limit'] = self.show_time_limit
        context['show_memory_limit'] = self.show_memory_limit
        if self.request.user.is_authenticated:
            try:
                context['live_participation'] = (
                    self.request.profile.contest_history.get(
                        contest=self.object,
                        virtual=ContestParticipation.LIVE,
                    )
                )
            except ContestParticipation.DoesNotExist:
                context['live_participation'] = None
                context['has_joined'] = False
            else:
                context['has_joined'] = True
        else:
            context['live_participation'] = None
            context['has_joined'] = False

        context['now'] = self.object._now
        context['is_in_contest'] = self.is_in_contest
        context['is_editor'] = self.is_editor
        context['is_tester'] = self.is_tester
        context['can_edit'] = self.can_edit

        if not self.object.og_image or not self.object.summary:
            metadata = generate_opengraph('generated-meta-contest:%d' % self.object.id,
                                          self.object.description, 'contest')
        context['meta_description'] = self.object.summary or metadata[0]
        context['og_image'] = self.object.og_image or metadata[1]
        context['has_moss_api_key'] = settings.MOSS_API_KEY is not None
        context['logo_override_image'] = self.object.logo_override_image
        if not context['logo_override_image'] and self.object.organization:
            context['logo_override_image'] = self.object.organization.logo_override_image

        context['is_ICPC_format'] = (self.object.format.name == ICPCContestFormat.name)
        return context

    def get_object(self, queryset=None):
        contest = super(ContestMixin, self).get_object(queryset)

        profile = self.request.profile
        if (profile is not None and
                ContestParticipation.objects.filter(id=profile.current_contest_id, contest_id=contest.id).exists()):
            return contest

        try:
            contest.access_check(self.request.user)
        except Contest.PrivateContest:
            raise PrivateContestError(contest.name, contest.is_private, contest.is_organization_private,
                                      contest.organization)
        except Contest.Inaccessible:
            raise Http404()
        else:
            return contest

    def dispatch(self, request, *args, **kwargs):
        try:
            return super(ContestMixin, self).dispatch(request, *args, **kwargs)
        except Http404:
            key = kwargs.get(self.slug_url_kwarg, None)
            if key:
                return generic_message(request, _('No such contest'),
                                       _('Could not find a contest with the key "%s".') % key)
            else:
                return generic_message(request, _('No such contest'),
                                       _('Could not find such contest.'))
        except PrivateContestError as e:
            return render(request, 'contest/private.html', {
                'error': e, 'title': _('Access to contest "%s" denied') % e.name,
            }, status=403)
        except PermissionDenied as e:
            return generic_message(request, _('Permission denied'), e)

    def show_entry_form(self, form=None):
        contest = self.object
        return render(self.request, 'contest/access_code.html', {
            'form': form or ContestEntryForm(),
            'contest': contest,
            'title': contest.name,
            'needs_terms': bool(not self.can_edit and contest.terms),
            'needs_access_code': bool(not self.can_edit and contest.access_code),
        })

    def handle_entry_post(self, request, action):
        contest = self.object
        form = ContestEntryForm(request.POST)
        if not form.is_valid():
            return self.show_entry_form(form)
        if not self.can_edit and contest.terms and not form.cleaned_data.get('terms_agreed'):
            form.add_error('terms_agreed', _('You must agree to the terms to continue.'))
            return self.show_entry_form(form)
        if not self.can_edit and contest.access_code and \
                form.cleaned_data.get('access_code') != contest.access_code:
            form.add_error('access_code', _('Wrong access code.'))
            return self.show_entry_form(form)
        return action(request)


class ContestDetail(ContestMixin, TitleMixin, CommentedDetailView):
    template_name = 'contest/contest.html'

    def is_comment_locked(self):
        if self.object.use_clarifications:
            now = timezone.now()
            if self.is_in_contest or (self.object.start_time <= now and now <= self.object.end_time):
                return True

        return super(ContestDetail, self).is_comment_locked()

    def get_comment_page(self):
        return 'c:%s' % self.object.key

    def get_title(self):
        return self.object.name

    def get_context_data(self, **kwargs):
        context = super(ContestDetail, self).get_context_data(**kwargs)
        context['can_view_all_problems'] = self.can_view_all_problems
        context['contest_problems'] = Problem.objects.filter(contests__contest=self.object) \
            .order_by('contests__order').defer('description') \
            .annotate(has_public_editorial=Case(
                When(solution__is_public=True, solution__publish_on__lte=timezone.now(), then=True),
                default=False,
                output_field=BooleanField(),
            )) \
            .add_i18n_name(self.request.LANGUAGE_CODE)

        # convert to problem points in contest instead of actual points
        points_list = list(self.object.contest_problems.values_list('points').order_by('order'))
        for idx, p in enumerate(context['contest_problems']):
            p.points = points_list[idx][0]

        context['metadata'] = {
            'has_public_editorials': any(
                problem.is_public and problem.has_public_editorial for problem in context['contest_problems']
            ) if self.object.ended else False,
        }
        context['metadata'].update(
            **self.object.contest_problems
            .annotate(
                partials_enabled=F('partial').bitand(F('problem__partial')),
                pretests_enabled=F('is_pretested').bitand(F('contest__run_pretests_only')),
            )
            .aggregate(
                has_partials=Sum('partials_enabled', output_field=BooleanField()),
                has_pretests=Sum('pretests_enabled', output_field=BooleanField()),
                has_submission_cap=Sum('max_submissions'),
                problem_count=Count('id'),
            ),
        )

        clarifications = ProblemClarification.objects.filter(problem__in=self.object.problems.all())
        context['has_clarifications'] = clarifications.count() > 0
        context['clarifications'] = clarifications.order_by('-date')
        announcements = ContestAnnouncement.objects.filter(contest=self.object)
        context['has_announcements'] = announcements.count() > 0
        context['announcements'] = announcements.order_by('-date')
        context['can_announce'] = self.object.is_editable_by(self.request.user)

        authenticated = self.request.user.is_authenticated
        context['completed_problem_ids'] = user_completed_ids(self.request.profile) if authenticated else []
        context['attempted_problem_ids'] = user_attempted_ids(self.request.profile) if authenticated else []

        context['can_download_data'] = bool(settings.DMOJ_CONTEST_DATA_DOWNLOAD)

        return context


class ContestComments(ContestMixin, CommentedDetailView):
    template_name = 'contest/comments-tab.html'
    skip_comment_list = False

    def is_comment_locked(self):
        if self.object.use_clarifications:
            now = timezone.now()
            if self.is_in_contest or (self.object.start_time <= now and now <= self.object.end_time):
                return True

        return super(ContestComments, self).is_comment_locked()

    def get_comment_page(self):
        return 'c:%s' % self.object.key


class ContestAllProblems(ContestMixin, TitleMixin, DetailView):
    template_name = 'contest/contest-all-problems.html'

    def get_title(self):
        return self.object.name

    def get_context_data(self, **kwargs):
        context = super(ContestAllProblems, self).get_context_data(**kwargs)

        if not self.can_view_all_problems:
            raise Http404()

        context['contest_problems'] = Problem.objects.filter(contests__contest=self.object) \
            .order_by('contests__order') \
            .add_i18n_name(self.request.LANGUAGE_CODE) \
            .add_i18n_description(self.request.LANGUAGE_CODE)

        # convert to problem points in contest instead of actual points
        points_list = list(self.object.contest_problems.values_list('points').order_by('order'))
        for idx, p in enumerate(context['contest_problems']):
            p.points = points_list[idx][0]

        authenticated = self.request.user.is_authenticated
        context['completed_problem_ids'] = user_completed_ids(self.request.profile) if authenticated else []
        context['attempted_problem_ids'] = user_attempted_ids(self.request.profile) if authenticated else []

        return context


class ContestClone(ContestMixin, PermissionRequiredMixin, TitleMixin, SingleObjectFormView):
    title = gettext_lazy('Clone Contest')
    template_name = 'contest/clone.html'
    form_class = ContestCloneForm
    permission_required = 'judge.clone_contest'
    permission_denied_message = _('You are not allowed to clone contests.')

    def get_object(self, queryset=None):
        contest = super().get_object(queryset)
        if not contest.is_editable_by(self.request.user):
            raise PermissionDenied(_('You are not allowed to edit this contest.'))
        return contest

    def form_valid(self, form):
        contest = self.object

        # Using list() to force QuerySets evaluation, as `contest.pk = None` affects these queries
        tags = list(contest.tags.all())
        organization = contest.organization
        private_contestants = list(contest.private_contestants.all())
        view_contest_scoreboard = list(contest.view_contest_scoreboard.all())
        contest_problems = list(contest.contest_problems.all()) if form.cleaned_data['copy_problems'] else []
        old_key = contest.key

        contest.pk = None
        contest.is_visible = False
        contest.user_count = 0
        contest.virtual_count = 0
        contest.locked_after = None
        contest.key = form.cleaned_data['key']
        with revisions.create_revision(atomic=True):
            contest.save()
            contest.tags.set(tags)
            contest.organization = organization
            contest.private_contestants.set(private_contestants)
            contest.view_contest_scoreboard.set(view_contest_scoreboard)
            contest.authors.add(self.request.profile)

            for problem in contest_problems:
                problem.contest = contest
                problem.pk = None
            ContestProblem.objects.bulk_create(contest_problems)

            revisions.set_user(self.request.user)
            revisions.set_comment(_('Cloned contest from %s') % old_key)

        return HttpResponseRedirect(reverse('contest_edit', args=(contest.key,)))


class ContestAnnounce(ContestMixin, TitleMixin, SingleObjectFormView):
    title = gettext_lazy('Create contest announcement')
    template_name = 'contest/create-announcement.html'
    form_class = ContestAnnouncementForm

    def get_object(self, queryset=None):
        contest = super().get_object(queryset)
        if not contest.is_editable_by(self.request.user):
            raise PermissionDenied(_('You are not allowed to edit this contest.'))
        return contest

    def form_valid(self, form):
        contest = self.object

        announcement = form.save(commit=False)
        announcement.contest = contest
        announcement.save()

        return HttpResponseRedirect(reverse('contest_view', args=(contest.key,)))


class ContestEntryForm(forms.Form):
    terms_agreed = forms.BooleanField(required=False, label=_('I agree to the terms and conditions'))
    access_code = forms.CharField(max_length=255, required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['access_code'].widget.attrs.update({'autocomplete': 'off'})


class ContestRegister(LoginRequiredMixin, ContestMixin, SingleObjectMixin, View):
    def get(self, request, *args, **kwargs):
        self.object = self.get_object()
        return self.show_entry_form()

    def post(self, request, *args, **kwargs):
        self.object = self.get_object()
        return self.handle_entry_post(request, self.register_contest)

    def register_contest(self, request):
        if self.is_editor or self.is_tester:
            return generic_message(request, _('Cannot register'),
                                   _('You cannot register for this contest.'))
        contest = self.object
        profile = request.profile

        if not request.user.is_superuser and contest.banned_users.filter(id=profile.id).exists():
            return generic_message(request, _('Banned from joining'),
                                   _('You have been declared persona non grata for this contest. '
                                     'You are permanently barred from joining this contest.'))

        if not contest.require_registration:
            return generic_message(request, _('Cannot register'),
                                   _('Registration is not required for this contest.'))

        if not contest.can_register:
            return generic_message(request, _('Cannot register'),
                                   _('You cannot register for this contest now.'))

        if contest.ended:
            return generic_message(request, _('Contest has ended'),
                                   _('"%s" has ended.') % contest.name)
        else:
            try:
                ContestParticipation.objects.get(
                    contest=contest, user=profile, virtual=0,
                )
            except ContestParticipation.DoesNotExist:
                ContestParticipation.objects.create(
                    contest=contest, user=profile, virtual=0,
                    real_start=datetime(1970, 1, 1, tzinfo=timezone.utc),
                )
            else:
                return generic_message(request, _('Already registered'),
                                       _('You have already registered for this contest.'))

        contest._updating_stats_only = True
        contest.update_user_count()
        return HttpResponseRedirect(reverse('contest_view', args=(contest.key,)))


class ContestJoin(LoginRequiredMixin, ContestMixin, SingleObjectMixin, View):
    def get(self, request, *args, **kwargs):
        self.object = self.get_object()
        return self.show_entry_form()

    def post(self, request, *args, **kwargs):
        self.object = self.get_object()
        return self.handle_entry_post(request, self.join_contest)

    def join_contest(self, request):
        contest = self.object
        can_only_spectate = self.is_editor or self.is_tester

        if not contest.can_join and not can_only_spectate:
            return generic_message(request, _('Contest not ongoing'),
                                   _('"%s" is not currently ongoing.') % contest.name)

        profile = request.profile

        if not request.user.is_superuser and contest.banned_users.filter(id=profile.id).exists():
            return generic_message(request, _('Banned from joining'),
                                   _('You have been declared persona non grata for this contest. '
                                     'You are permanently barred from joining this contest.'))

        # Conditions for joining a contest:
        #   - If contest has ended, allow virtual joining iff:
        #       - contest.disallow_virtual is False
        #   - If contest is ongoing, allow joining iff:
        #       - Not editor or tester
        #       - Registered if registration windows has ended
        #   - Editors/Testers can only spectate live contests

        if contest.ended:
            if contest.disallow_virtual:
                return generic_message(request, _('Virtual joining not allowed'),
                                       _('Virtual joining is not allowed for this contest.'))

            while True:
                virtual_id = max((ContestParticipation.objects.filter(contest=contest, user=profile)
                                  .aggregate(virtual_id=Max('virtual'))['virtual_id'] or 0) + 1, 1)
                try:
                    participation = ContestParticipation.objects.create(
                        contest=contest, user=profile, virtual=virtual_id,
                        real_start=timezone.now(),
                    )
                # There is obviously a race condition here, so we keep trying until we win the race.
                except IntegrityError:
                    pass
                else:
                    break
        else:
            SPECTATE = ContestParticipation.SPECTATE
            LIVE = ContestParticipation.LIVE
            try:
                participation = ContestParticipation.objects.get(
                    contest=contest, user=profile, virtual=(SPECTATE if can_only_spectate else LIVE),
                )
            except ContestParticipation.DoesNotExist:
                if contest.require_registration and not contest.can_register and not can_only_spectate:
                    return generic_message(request, _('Not registered'),
                                           _('You are not registered for this contest.'))

                participation = ContestParticipation.objects.create(
                    contest=contest, user=profile, virtual=(SPECTATE if can_only_spectate else LIVE),
                    real_start=timezone.now(),
                )
            else:
                if participation.pre_registered:
                    # Pre-registered. First time joining.
                    participation.real_start = timezone.now()
                    participation.save()

                if participation.ended:
                    participation = ContestParticipation.objects.get_or_create(
                        contest=contest, user=profile, virtual=SPECTATE,
                        defaults={'real_start': timezone.now()},
                    )[0]

        profile.current_contest = participation
        profile.save()
        contest._updating_stats_only = True
        contest.update_user_count()
        return HttpResponseRedirect(reverse('contest_view', args=(contest.key,)))


class ContestLeave(LoginRequiredMixin, ContestMixin, SingleObjectMixin, View):
    def dispatch(self, request, *args, **kwargs):
        if request.method != 'POST':
            return HttpResponseForbidden()

        return super(ContestLeave, self).dispatch(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        contest = self.get_object()

        profile = request.profile
        if profile.current_contest is None or profile.current_contest.contest_id != contest.id:
            return generic_message(request, _('No such contest'),
                                   _('You are not in contest "%s".') % contest.key, 404)

        profile.remove_contest()
        return HttpResponseRedirect(reverse('contest_view', args=(contest.key,)))


ContestDay = namedtuple('ContestDay', 'date is_pad is_today starts ends oneday')


class ContestCalendar(TitleMixin, ContestListMixin, TemplateView):
    firstweekday = SUNDAY
    template_name = 'contest/calendar.html'

    def get(self, request, *args, **kwargs):
        try:
            self.year = int(kwargs['year'])
            self.month = int(kwargs['month'])
        except (KeyError, ValueError):
            raise ImproperlyConfigured('ContestCalendar requires integer year and month')
        self.today = timezone.now().date()
        return self.render()

    def render(self):
        context = self.get_context_data()
        return self.render_to_response(context)

    def get_contest_data(self, start, end):
        end += timedelta(days=1)
        contests = self.get_queryset().filter(Q(start_time__gte=start, start_time__lt=end) |
                                              Q(end_time__gte=start, end_time__lt=end))
        starts, ends, oneday = (defaultdict(list) for i in range(3))
        for contest in contests:
            start_date = timezone.localtime(contest.start_time).date()
            end_date = timezone.localtime(contest.end_time - timedelta(seconds=1)).date()
            if start_date == end_date:
                oneday[start_date].append(contest)
            else:
                starts[start_date].append(contest)
                ends[end_date].append(contest)
        return starts, ends, oneday

    def get_table(self):
        calendar = Calendar(self.firstweekday).monthdatescalendar(self.year, self.month)
        starts, ends, oneday = self.get_contest_data(make_aware(datetime.combine(calendar[0][0], time.min)),
                                                     make_aware(datetime.combine(calendar[-1][-1], time.min)))
        return [[ContestDay(
            date=date, is_pad=date.month != self.month,
            is_today=date == self.today, starts=starts[date], ends=ends[date], oneday=oneday[date],
        ) for date in week] for week in calendar]

    def get_context_data(self, **kwargs):
        context = super(ContestCalendar, self).get_context_data(**kwargs)

        try:
            month = date(self.year, self.month, 1)
        except ValueError:
            raise Http404()
        else:
            context['title'] = _('Contests in %(month)s') % {'month': date_filter(month, _('F Y'))}

        dates = Contest.objects.aggregate(min=Min('start_time'), max=Max('end_time'))
        min_month = (self.today.year, self.today.month)
        if dates['min'] is not None:
            min_month = dates['min'].year, dates['min'].month
        max_month = (self.today.year, self.today.month)
        if dates['max'] is not None:
            max_month = max((dates['max'].year, dates['max'].month), (self.today.year, self.today.month))

        month = (self.year, self.month)
        if month < min_month or month > max_month:
            # 404 is valid because it merely declares the lack of existence, without any reason
            raise Http404()

        context['now'] = timezone.now()
        context['calendar'] = self.get_table()
        context['curr_month'] = date(self.year, self.month, 1)

        if month > min_month:
            context['prev_month'] = date(self.year - (self.month == 1), 12 if self.month == 1 else self.month - 1, 1)
        else:
            context['prev_month'] = None

        if month < max_month:
            context['next_month'] = date(self.year + (self.month == 12), 1 if self.month == 12 else self.month + 1, 1)
        else:
            context['next_month'] = None
        return context


class ContestICal(TitleMixin, ContestListMixin, BaseListView):
    def generate_ical(self):
        cal = ICalendar()
        cal.add('prodid', '-//DMOJ//NONSGML Contests Calendar//')
        cal.add('version', '2.0')

        now = timezone.now().astimezone(timezone.utc)
        domain = self.request.get_host()
        for contest in self.get_queryset():
            event = Event()
            event.add('uid', f'contest-{contest.key}@{domain}')
            event.add('summary', contest.name)
            event.add('location', self.request.build_absolute_uri(contest.get_absolute_url()))
            event.add('dtstart', contest.start_time.astimezone(timezone.utc))
            event.add('dtend', contest.end_time.astimezone(timezone.utc))
            event.add('dtstamp', now)
            cal.add_component(event)
        return cal.to_ical()

    def render_to_response(self, context, **kwargs):
        return HttpResponse(self.generate_ical(), content_type='text/calendar')


class ContestStats(TitleMixin, ContestMixin, DetailView):
    template_name = 'contest/stats.html'

    def get_title(self):
        return _('%s Statistics') % self.object.name

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)

        if not self.object.can_see_full_submission_list(self.request.user):
            raise Http404()

        queryset = Submission.objects.filter(contest_object=self.object, date__gt=self.object.start_time)

        ac_count = Count(Case(When(result='AC', then=Value(1)), output_field=IntegerField()))
        ac_rate = CombinedExpression(ac_count / Count('problem'), '*', Value(100.0), output_field=FloatField())

        status_count_queryset = list(
            queryset.values('problem__code', 'result').annotate(count=Count('result'))
                    .values_list('problem__code', 'result', 'count'),
        )
        labels, codes = [], []
        contest_problems = self.object.contest_problems.order_by('order').values_list('problem__name', 'problem__code')
        if contest_problems:
            labels, codes = zip(*contest_problems)
        num_problems = len(labels)
        status_counts = [[] for i in range(num_problems)]
        for problem_code, result, count in status_count_queryset:
            if problem_code in codes:
                status_counts[codes.index(problem_code)].append((result, count))

        result_data = defaultdict(partial(list, [0] * num_problems))
        for i in range(num_problems):
            for category in _get_result_data(defaultdict(int, status_counts[i]))['categories']:
                result_data[category['code']][i] = category['count']

        language_id_to_name = {id: name for id, name in Language.objects.values_list('id', 'name')}

        def id_to_name(data):
            return (language_id_to_name[data[0]], data[1])

        stats = {
            'problem_status_count': get_stacked_bar_chart(
                labels, result_data, settings.DMOJ_STATS_SUBMISSION_RESULT_COLORS,
            ),
            'problem_ac_rate': get_bar_chart(
                queryset.values('contest__problem__order', 'problem__name').annotate(ac_rate=ac_rate)
                        .order_by('contest__problem__order').values_list('problem__name', 'ac_rate'),
            ),
            'language_count': get_pie_chart(
                list(map(id_to_name, queryset.values('language_id').annotate(count=Count('language_id'))
                         .filter(count__gt=0).order_by('-count').values_list('language_id', 'count'))),
            ),
            'language_ac_rate': get_bar_chart(
                list(map(id_to_name, queryset.values('language_id').annotate(ac_rate=ac_rate)
                         .filter(ac_rate__gt=0).values_list('language_id', 'ac_rate'))),
            ),
        }

        context['stats'] = mark_safe(json.dumps(stats))

        return context

    def dispatch(self, request, *args, **kwargs):
        self.object = self.get_object()
        if not self.can_edit:
            raise Http404()
        return super().dispatch(request, *args, **kwargs)


def _submission_count():
    # this is faster than Count('submission') due to JOIN + GROUP BY doesn't take
    # advantage of the index.
    return Coalesce(Subquery(
        ContestSubmission.objects.filter(participation=OuterRef('pk')).order_by()
        .values('participation').annotate(c=Count('id')).values('c'),
    ), 0)


def base_contest_ranking_queryset(contest):
    return contest.users.filter(virtual__gt=ContestParticipation.SPECTATE) \
        .annotate(submission_count=_submission_count()) \
        .order_by('is_disqualified', '-score', 'cumtime', 'tiebreaker', '-submission_count')


def base_contest_frozen_ranking_queryset(contest):
    return contest.users.filter(virtual__gt=ContestParticipation.SPECTATE) \
        .annotate(submission_count=_submission_count()) \
        .order_by('is_disqualified', '-frozen_score', 'frozen_cumtime', 'frozen_tiebreaker', '-submission_count')


def _serialize_user(row, user_url_tpl, org_url_tpl, orgs):
    """Serialize the user/profile portion of a participation row into a JSON-safe dict."""
    username = row['user__user__username']
    display_name = row['user__username_display_override'] or username
    org_name, org_slug, org_logo = orgs.get(row['_org_id'], (None, None, None))
    badge_mini = row['_badge_mini']
    badge_name = row['_badge_name']

    return {
        'username': username,
        'display_name': display_name,
        'name': row['user__user__first_name'],
        'css_class': Profile.get_user_css_class(row['user__display_rank'], row['user__rating']),
        'group': row['user__group'] or None,
        'url': user_url_tpl.replace('__USERNAME__', username),
        'organization': {
            'name': org_name,
            'url': org_url_tpl.replace('__SLUG__', org_slug),
            'logo': org_logo or None,
        } if org_name else None,
        'badge': {
            'mini': badge_mini,
            'name': badge_name,
        } if badge_mini else None,
    }


def _serialize_format_data(contest, problems, raw_format_data, frozen):
    """Transform raw format_data into an API-safe dict keyed by problem id."""
    result = {}
    for prob in problems:
        pid = str(prob.id)
        raw = (raw_format_data or {}).get(pid)
        if raw is not None:
            result[pid] = contest.format.get_format_data_for_api(raw, prob.points, frozen)
    return result


def make_contest_ranking_json(contest, problems, queryset, frozen=False):
    # Pre-compute URL templates once to avoid per-row reverse() overhead.
    _user_url_tpl = reverse('user_page', args=['__USERNAME__'])
    _org_url_tpl = reverse('organization_home', args=['__SLUG__'])

    # The user's first organisation (replicates Profile.organization). One subquery for the id,
    # then a single lookup of the distinct orgs.
    _org_qs = Organization.objects.filter(
        member=OuterRef('user'), is_unlisted=False,
    ).order_by('name', 'id')

    queryset = queryset.annotate(
        _org_id=Subquery(_org_qs.values('id')[:1]),
        _badge_mini=F('user__display_badge__mini'),
        _badge_name=F('user__display_badge__name'),
    ).values(
        'id', 'score', 'frozen_score', 'cumtime', 'frozen_cumtime',
        'tiebreaker', 'frozen_tiebreaker', 'is_disqualified', 'virtual',
        'format_data',
        'user_id', 'user__display_rank', 'user__rating',
        'user__username_display_override', 'user__group',
        'user__user__username', 'user__user__first_name',
        'rating__rating',
        '_org_id', '_badge_mini', '_badge_name',
    )

    rows = list(queryset)
    org_ids = {row['_org_id'] for row in rows} - {None}
    orgs = {pk: rest for pk, *rest in Organization.objects.filter(id__in=org_ids)
            .values_list('id', 'name', 'slug', 'logo_override_image')} if org_ids else {}

    participations_data = []
    for row in rows:
        participations_data.append({
            'id': row['id'],
            'score': float(row['frozen_score'] if frozen else row['score']),
            'cumtime': float(row['frozen_cumtime'] if frozen else row['cumtime']),
            'tiebreaker': float(row['frozen_tiebreaker'] if frozen else row['tiebreaker']),
            'is_disqualified': row['is_disqualified'],
            'virtual': row['virtual'],
            'rating': row['rating__rating'],
            'user': _serialize_user(row, _user_url_tpl, _org_url_tpl, orgs),
            'format_data': _serialize_format_data(contest, problems, row['format_data'], frozen),
        })
    return participations_data


def _add_ranks_to_participation_json(participations):
    rank = 0
    delta = 1
    last_key = None
    for p in participations:
        key = (p['is_disqualified'], p['score'], p['cumtime'], p['tiebreaker'])
        if key != last_key:
            rank += delta
            delta = 0
        delta += 1
        p['rank'] = rank
        last_key = key


class ContestRankingBase(ContestMixin, TitleMixin, DetailView):
    template_name = 'contest/ranking.html'
    tab = None

    def get_title(self):
        raise NotImplementedError()

    def get_content_title(self):
        return self.object.name

    @property
    def is_frozen(self):
        return False

    def check_can_see_own_scoreboard(self):
        if not self.object.can_see_own_scoreboard(self.request.user):
            raise Http404()

    def _build_json_base(self):
        """Returns (problems, problems_data, contest_dict) with fields shared by all ranking JSON views."""
        contest = self.object
        problems = list(
            contest.contest_problems.select_related('problem').defer('problem__description').order_by('order'),
        )
        problems_data = [
            {
                'id': prob.id,
                'code': prob.problem.code,
                'label': contest.get_label_for_problem(i),
                'name': prob.problem.name,
                'points': float(prob.points),
                'is_pretested': prob.is_pretested,
                'url': reverse('problem_detail', args=[prob.problem.code]),
            }
            for i, prob in enumerate(problems)
        ]
        contest_data = {
            'key': contest.key,
            'format': contest.format_name,
            'format_config': contest.format.config,
            'can_edit': self.can_edit,
            **({
                'admin_url_template': reverse(
                    'admin:judge_contestparticipation_change',
                    args=[0],
                ).replace('/0/', '/__ID__/'),
                'can_change_participation': self.request.user.has_perm(
                    'judge.change_contestparticipation',
                ),
                'disqualify_url': reverse('contest_participation_disqualify', args=[contest.key]),
            } if self.can_edit else {}),
            'points_precision': contest.points_precision,
            'run_pretests_only': contest.run_pretests_only,
            'ended': contest.ended,
            'url_templates': {
                'all_submissions': reverse('contest_all_user_submissions', args=[contest.key, '__USERNAME__']),
                'problem_submissions': reverse(
                    'contest_user_submissions',
                    args=[contest.key, '__USERNAME__', '__PROBLEM__'],
                ),
            },
            'rating_config': {
                'values': RATING_VALUES,
                'classes': RATING_CLASS,
                'names': RATING_LEVELS,
            },
        }
        return problems, problems_data, contest_data

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        self.check_can_see_own_scoreboard()
        context['tab'] = self.tab
        return context


class ContestRanking(ContestRankingBase):
    tab = 'ranking'
    show_virtual = False

    def get_title(self):
        return _('%s Rankings') % self.object.name

    @cached_property
    def is_frozen(self):
        return self.object.is_frozen and not self.can_edit

    @cached_property
    def _virtual_participation(self):
        p = self.request.participation
        if (p is not None and
                p.contest_id == self.object.id and
                p.virtual > ContestParticipation.LIVE and
                self.object.can_replay):
            return p
        return None

    @property
    def bypass_cache_ranking(self):
        return (
            self.object.scoreboard_cache_timeout == 0 or
            self.can_edit or
            (self.request.user.is_authenticated and not self.object.can_see_full_scoreboard(self.request.user))
        )

    @cached_property
    def can_show_virtual(self):
        contest = self.object
        return contest.ended and not contest.disallow_virtual

    def _resolve_show_virtual(self):
        if not self.can_show_virtual:
            self.show_virtual = False
        elif 'show_virtual' in self.request.GET:
            self.show_virtual = self.request.session['show_virtual'] = \
                self.request.GET.get('show_virtual').lower() == 'true'
        else:
            self.show_virtual = self.request.session.get('show_virtual', False)

    def get_ranking_queryset(self):
        if self.is_frozen:
            queryset = base_contest_frozen_ranking_queryset(self.object)
        else:
            queryset = base_contest_ranking_queryset(self.object)
        if not self.show_virtual:
            queryset = queryset.filter(virtual=ContestParticipation.LIVE)
        return queryset

    @property
    def _show_full_ranking(self):
        return self.object.can_see_full_scoreboard(self.request.user)

    @property
    def json_cache_key(self):
        return f'contest_ranking_json_{self.object.key}_{self.show_virtual}_{self.is_frozen}_' \
               f'{self.request.LANGUAGE_CODE}'

    def _build_ranking_json_data(self):
        contest = self.object
        problems, problems_data, contest_data = self._build_json_base()

        if not self._show_full_ranking:
            queryset = contest.users.filter(user=self.request.profile, virtual=ContestParticipation.LIVE)
            participations = make_contest_ranking_json(contest, problems, queryset)
            for p in participations:
                p['rank'] = '???'
        else:
            queryset = self.get_ranking_queryset()
            participations = make_contest_ranking_json(contest, problems, queryset, frozen=self.is_frozen)
            _add_ranks_to_participation_json(participations)

        contest_data['is_frozen'] = self.is_frozen
        contest_data['has_rating'] = contest.ratings.exists()

        return {'contest': contest_data, 'problems': problems_data, 'participations': participations}

    def _build_virtual_json_data(self):
        virtual_part = self._virtual_participation
        contest = self.object
        problems, problems_data, contest_data = self._build_json_base()
        contest_data['is_frozen'] = self.is_frozen
        contest_data['has_rating'] = contest.ratings.exists()

        own_cs = ContestSubmission.objects.filter(participation=virtual_part)
        extra = contest.format.get_replay_extra(own_cs)
        own_subs = []
        for sub_id, prob_id, points, result, sub_date in (
            own_cs
            .values_list('submission_id', 'problem_id', 'points', 'submission__result', 'submission__date')
            .order_by('submission__date')
        ):
            if result in (None, 'CE', 'IE'):
                continue
            t = (sub_date - virtual_part.real_start).total_seconds()
            own_subs.append([prob_id, float(points), round(t, 3)])
            if extra is not None:
                own_subs[-1].append(extra.get(sub_id))

        profile = self.request.profile
        _user_url_tpl = reverse('user_page', args=['__USERNAME__'])
        username = profile.user.username
        return {
            'contest': contest_data,
            'problems': problems_data,
            'own': {
                'id': virtual_part.id,
                'real_start': int(virtual_part.real_start.timestamp()),
                'is_disqualified': virtual_part.is_disqualified,
                'virtual': virtual_part.virtual,
                'rating': profile.rating,
                'user': {
                    'username': username,
                    'display_name': profile.username_display_override or username,
                    'name': profile.user.first_name,
                    'css_class': profile.css_class,
                    'group': profile.group or None,
                    'url': _user_url_tpl.replace('__USERNAME__', username),
                    'organization': None,
                    'badge': None,
                },
                'subs': own_subs,
            },
        }

    def get_cached_json_ranking_data(self):
        if self._virtual_participation:
            return self._build_virtual_json_data()
        if self.bypass_cache_ranking:
            return self._build_ranking_json_data()
        cached = cache.get(self.json_cache_key)
        if cached is None:
            cached = self._build_ranking_json_data()
            cache.set(self.json_cache_key, cached, self.object.scoreboard_cache_timeout)
        return cached

    def _inject_replay_url(self, data):
        contest = self.object
        if not contest.can_replay or 'contest' not in data:
            return data
        return {
            **data,
            'contest': {
                **data['contest'],
                'replay_url': reverse('contest_replay_data', args=[contest.key, contest.replay_version]),
                'replay_duration': int((contest.end_time - contest.start_time).total_seconds()),
                'supports_frozen': contest.format.supports_frozen,
            },
        }

    def get(self, request, *args, **kwargs):
        if 'data' in request.GET:
            self.object = self.get_object()
            self._resolve_show_virtual()
            self.check_can_see_own_scoreboard()
            return JsonResponse(self._inject_replay_url(self.get_cached_json_ranking_data()))
        return super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        self._resolve_show_virtual()
        context = super().get_context_data(**kwargs)
        context['has_rating'] = self.object.ratings.exists()
        context['show_virtual'] = self.show_virtual
        context['can_show_virtual'] = self.can_show_virtual
        context['has_ghosts'] = self.object.csv_ranking == Contest.HAS_GHOST_PARTICIPATION and self.object.can_replay
        context['is_frozen'] = self.is_frozen
        context['cache_timeout'] = 0 if self.bypass_cache_ranking else self.object.scoreboard_cache_timeout
        context['can_see_full_submission_list'] = self.object.can_see_full_submission_list(self.request.user)
        ranking_json = json.dumps(self._inject_replay_url(self.get_cached_json_ranking_data()))
        # Same as ranking_json.translate(_json_script_escapes), but much much faster
        for char, escaped in _json_script_escapes.items():
            ranking_json = ranking_json.replace(chr(char), escaped)
        context['ranking_json'] = ranking_json
        return context


class ContestPublicRanking(ContestRanking):
    def check_can_see_own_scoreboard(self):
        # ignore this check, we want to show the scoreboard to everyone
        pass

    @property
    def _show_full_ranking(self):
        return True

    def get_object(self, queryset=None):
        # The ranking access code is the gate here, so skip the private contest check
        return super(ContestMixin, self).get_object(queryset)

    def get(self, request, *args, **kwargs):
        self.object = self.get_object()
        ranking_access_code = self.object.ranking_access_code
        if not ranking_access_code:
            return generic_message(request, _('Ranking is hidden'), _('The public ranking is disabled.'))
        if ranking_access_code != request.GET.get('code'):
            return generic_message(request, _('Ranking access code required'),
                                   _('You need to provide a valid ranking access code to access this page.'))
        if self.object._now >= self.object.end_time - timedelta(hours=1):
            return generic_message(request, _('Ranking is hidden'),
                                   _('Ranking is not public in the last 1 hour of the contest.'))

        return super().get(request, *args, **kwargs)


class ContestOfficialRanking(ContestRankingBase):
    template_name = 'contest/official-ranking.html'
    ranking_table_template = get_template('contest/official-ranking-table.html')
    tab = 'official_ranking'

    def get_title(self):
        return _('%s Official Rankings') % self.object.name

    def get_rendered_ranking_table(self):
        users, problems, total_ac = self.get_ranking_list()
        return self.ranking_table_template.render(request=self.request, context={
            'table_id': 'ranking-table',
            'users': users,
            'problems': problems,
            'total_ac': total_ac,
            'contest': self.object,
            'has_rating': self.object.ratings.exists(),
            'is_frozen': self.is_frozen,
            'perms': PermWrapper(self.request.user),
            'can_edit': self.can_edit,
            'is_ICPC_format': (self.object.format.name == ICPCContestFormat.name),
        })

    def get_ranking_list(self):
        def display_points(points):
            return format_html(
                '<td class="user-points">{points}</td>',
                points=floatformat(points),
            )

        users, problems = parse_csv_ranking(self.object.csv_ranking)

        for user in users:
            user['result_cell'] = display_points(user['total_score'])
            user['problem_cells'] = [display_points(points) for points in user['scores']]

        users = list(zip(range(1, len(users) + 1), users))

        return users, problems, {}

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['rendered_ranking_table'] = self.get_rendered_ranking_table()
        context['has_rating'] = False
        return context

    def get(self, request, *args, **kwargs):
        self.object = self.get_object()
        # HAS_GHOST_PARTICIPATION is a sentinel for the ghost-participations toggle, not real CSV data.
        if not self.object.csv_ranking or self.object.csv_ranking == Contest.HAS_GHOST_PARTICIPATION:
            raise Http404()

        # If the csv_ranking is an url, redirect to it
        # (the check is not perfect, but it's good enough)
        if self.object.csv_ranking.startswith('http'):
            return redirect(self.object.csv_ranking)

        return super().get(request, *args, **kwargs)


class ContestBalloons(ContestMixin, TitleMixin, DetailView):
    template_name = 'contest/balloons.html'

    def get_title(self):
        return self.object.name

    def get_accepted_submissions(self):
        queryset = Submission.objects.all()
        use_straight_join(queryset)
        queryset = queryset.filter(contest_object=self.object, result='AC', date__lt=self.object.frozen_time)
        queryset = submission_related(queryset).order_by('judged_date')

        # We only consider the first AC submission of each team in each problem
        # I don't really want to right a raw SQL query to do that so i do it here instead
        accepted_problems = set()
        submissions = []

        for submission in queryset:
            key = (submission.user.user.username, submission.problem.id)
            if key in accepted_problems:
                continue
            submissions.append(submission)
            accepted_problems.add(key)

        return submissions

    def get_context_data(self, **kwargs):
        context = super(ContestBalloons, self).get_context_data(**kwargs)
        context['balloons_done'] = max(0, int(self.request.GET.get('balloons_done', 0)) - 1)
        context['accept_submissions'] = self.get_accepted_submissions()[context['balloons_done']:]
        context['color_map'] = settings.VNOJ_BALLOON_COLORS
        return context

    def dispatch(self, request, *args, **kwargs):
        self.object = self.get_object()
        if self.can_edit or request.user.has_perm('judge.view_contest_balloons'):
            return super().dispatch(request, *args, **kwargs)
        else:
            return HttpResponseForbidden()


class ContestParticipationList(LoginRequiredMixin, ContestRankingBase):
    tab = 'participation'

    def get_title(self):
        return _('Your participation in %(contest)s') % {'contest': self.object.name}

    def _build_participation_json_data(self):
        contest = self.object
        problems, problems_data, contest_data = self._build_json_base()
        # Own participations only, so always show unfrozen results
        queryset = contest.users.filter(user=self.request.profile, virtual__gte=0).order_by('-virtual')
        participations = make_contest_ranking_json(contest, problems, queryset)
        for p in participations:
            p['rank'] = p['virtual']  # 0 = live, N = Nth virtual

        contest_data.update({
            'is_frozen': False,
            'has_rating': False,
            'mode': 'participation',
            'rank_header': str(_('Participation')),
            'ranking_url': reverse('contest_ranking', args=[contest.key]),
        })
        return {'contest': contest_data, 'problems': problems_data, 'participations': participations}

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['can_see_full_submission_list'] = self.object.can_see_full_submission_list(self.request.user)
        context['ranking_json'] = json.dumps(self._build_participation_json_data()).translate(_json_script_escapes)
        return context


class ContestParticipationDisqualify(ContestMixin, SingleObjectMixin, View):
    def get_object(self, queryset=None):
        contest = super().get_object(queryset)
        if not contest.is_editable_by(self.request.user):
            raise Http404()
        return contest

    def post(self, request, *args, **kwargs):
        self.object = self.get_object()

        try:
            participation = self.object.users.get(pk=request.POST.get('participation'))
        except ObjectDoesNotExist:
            pass
        else:
            participation.set_disqualified(not participation.is_disqualified)
        return HttpResponseRedirect(reverse('contest_ranking', args=(self.object.key,)))


def contest_replay_data_path(contest):
    replay_dir = os.path.join(settings.MEDIA_ROOT, settings.CONTEST_REPLAY_MEDIA_DIR)
    filename = f'{contest.key}_v{contest.replay_version}.json'
    return os.path.join(replay_dir, filename), filename


def build_contest_replay_data(contest):
    duration = int((contest.end_time - contest.start_time).total_seconds())

    problems = list(
        contest.contest_problems
        .select_related('problem').defer('problem__description').order_by('order'),
    )

    parts_qs = contest.users.filter(virtual=ContestParticipation.LIVE)
    participations_data = make_contest_ranking_json(contest, problems, parts_qs)
    for p in participations_data:
        del p['score'], p['cumtime'], p['tiebreaker'], p['format_data']

    live_cs = ContestSubmission.objects.filter(
        participation__contest=contest,
        participation__virtual=ContestParticipation.LIVE,
    )
    extra = contest.format.get_replay_extra(live_cs)
    subs_qs = (
        live_cs
        .values_list('submission_id', 'participation_id', 'problem_id', 'points', 'submission__result',
                     'submission__date')
        .order_by('submission__date')
    )

    subs = []
    for sub_id, part_id, prob_id, points, result, sub_date in subs_qs:
        if result in (None, 'CE', 'IE'):
            continue
        t = (sub_date - contest.start_time).total_seconds()
        subs.append([part_id, prob_id, float(points), round(t, 3)])
        if extra is not None:
            subs[-1].append(extra.get(sub_id))

    return {
        'start': int(contest.start_time.timestamp()),
        'duration': duration,
        'frozen': 0,
        'problems': [prob.id for prob in problems],
        'participations': participations_data,
        'subs': subs,
    }


def write_contest_replay_data(contest, data):
    filepath, filename = contest_replay_data_path(contest)
    os.makedirs(os.path.dirname(filepath), exist_ok=True)
    tmp = filepath + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(data, f, separators=(',', ':'))
    os.replace(tmp, filepath)
    return filepath, filename


class ContestReplayData(ContestMixin, SingleObjectMixin, View):
    def get(self, request, *args, **kwargs):
        contest = self.get_object()

        if not contest.can_replay:
            raise Http404()

        version = kwargs['version']
        if version != contest.replay_version:
            raise Http404()

        filepath, filename = self.prepare_replay_data(contest)

        if getattr(settings, 'DMOJ_CONTEST_REPLAY_INTERNAL', None):
            url_path = '%s/%s' % (settings.DMOJ_CONTEST_REPLAY_INTERNAL, filename)
        else:
            url_path = None

        response = HttpResponse(content_type='application/json')
        response['Cache-Control'] = 'public, max-age=31536000, immutable'
        add_file_response(request, response, url_path, filepath)
        return response

    def prepare_replay_data(self, contest):
        filepath, filename = contest_replay_data_path(contest)
        if not os.path.exists(filepath):
            write_contest_replay_data(contest, build_contest_replay_data(contest))
        return filepath, filename


def split_prefixes(value):
    return [prefix for prefix in re.split(r'[\s,]+', value or '') if prefix]


def prefixes_q(field, prefixes):
    q = Q()
    for prefix in prefixes:
        q |= Q(**{f'{field}__startswith': prefix})
    return q


def plan_add_problems(contest, prefixes):
    # Callers must pass non-empty prefixes: an empty Q() would match every problem.
    existing = {cp.problem_id: cp for cp in contest.contest_problems.select_related('problem')}
    matched = list(Problem.objects.filter(prefixes_q('code', prefixes)).order_by('code').only('id', 'code', 'name'))
    new = [problem for problem in matched if problem.id not in existing]
    final = sorted([cp.problem for cp in existing.values()] + new, key=attrgetter('code'))
    return {
        'matched': matched,
        'new': new,
        'skipped': [problem for problem in matched if problem.id in existing],
        'final': [(order, problem, existing[problem.id].order if problem.id in existing else None)
                  for order, problem in enumerate(final, start=1)],
    }


def plan_add_profiles(contest, prefixes):
    matched = list(Profile.objects.filter(prefixes_q('user__username', prefixes)).select_related('user')
                   .order_by('user__username'))
    joined = set(contest.users.filter(virtual=ContestParticipation.LIVE).values_list('user_id', flat=True))
    return {
        'matched': matched,
        'new': [profile for profile in matched if profile.id not in joined],
        'skipped': [profile for profile in matched if profile.id in joined],
    }


class ContestHelper(ContestMixin, TitleMixin, DetailView):
    template_name = 'contest/helper.html'

    def get_title(self):
        return _('Helper for %s') % self.object.name

    def get_object(self, queryset=None):
        if not self.request.user.is_superuser:
            raise Http404()
        return super().get_object(queryset)

    def get(self, request, *args, **kwargs):
        self.object = self.get_object()
        preview = request.GET.get('preview')
        if preview in ('problems', 'profiles'):
            prefixes = split_prefixes(request.GET.get('prefixes'))
            plan = prefixes and (plan_add_problems if preview == 'problems' else plan_add_profiles)(self.object,
                                                                                                    prefixes)
            return render(request, f'contest/helper-{preview}.html', {'plan': plan, 'contest': self.object})
        export = request.GET.get('export')
        if export == 'icpc':
            return self.export_icpc_result()
        if export == 'event_feed':
            return self.export_event_feed()
        if export == 'replay':
            return self.export_replay()
        return super().get(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        self.object = self.get_object()
        prefixes = split_prefixes(request.POST.get('prefixes'))
        action = request.POST.get('action')
        context = self.get_context_data(object=self.object, active_tab=action)
        if action == 'set_ranking_code':
            self.object.ranking_access_code = request.POST.get('ranking_access_code', '').strip()[:255]
            self.object.save(update_fields=['ranking_access_code'])
        elif prefixes and action == 'add_problems':
            try:
                points = int(request.POST.get('points') or 1)
            except ValueError:
                points = 1
            context['problem_result'] = self.add_problems(prefixes, points)
        elif prefixes and action == 'add_profiles':
            context['profile_result'] = self.add_profiles(
                prefixes, private=bool(request.POST.get('private')),
                close_registration=bool(request.POST.get('close_registration')),
            )
        return self.render_to_response(context)

    def add_problems(self, prefixes, points):
        contest = self.object
        with transaction.atomic():
            plan = plan_add_problems(contest, prefixes)
            ContestProblem.objects.bulk_create([
                ContestProblem(contest=contest, problem=problem, points=points, order=0) for problem in plan['new']
            ])
            # Renumber everything by code, so existing problems shift around the newly added ones.
            contest_problems = sorted(contest.contest_problems.select_related('problem'),
                                      key=lambda cp: cp.problem.code)
            for order, cp in enumerate(contest_problems, start=1):
                cp.order = order
            ContestProblem.objects.bulk_update(contest_problems, ['order'])
        return plan

    def add_profiles(self, prefixes, private, close_registration):
        contest = self.object
        with transaction.atomic():
            plan = plan_add_profiles(contest, prefixes)
            if private:
                contest.private_contestants.add(*plan['matched'])
                contest.is_private = True
            for profile in plan['new']:
                profile.current_contest = ContestParticipation.objects.create(
                    contest=contest, user=profile, virtual=ContestParticipation.LIVE, real_start=contest.start_time,
                )
                profile.save(update_fields=['current_contest'])
            if close_registration:
                # Close registration so nobody else can join.
                now = timezone.now()
                contest.registration_start = now - timedelta(days=1)
                contest.registration_end = now - timedelta(hours=1)
            contest.update_user_count()
        return plan

    def attachment(self, response, filename):
        response['Content-Disposition'] = f'attachment; filename="{filename}"'
        return response

    def export_icpc_result(self):
        response = HttpResponse(content_type='text/tab-separated-values; charset=utf-8')
        write_icpc_result(self.object, response, extra=bool(self.request.GET.get('extra')))
        return self.attachment(response, f'{self.object.key}_result.tsv')

    def export_event_feed(self):
        try:
            last_medals = [int(x) for x in self.request.GET.getlist('medal')]
        except ValueError:
            last_medals = []
        if len(last_medals) != 3:
            last_medals = [4, 8, 12]
        with translation.override('en'):
            root = build_event_feed(self.object, last_medals)
        response = HttpResponse(etree.tostring(root, encoding='utf-8', xml_declaration=True),
                                content_type='application/xml')
        return self.attachment(response, f'{self.object.key}_event_feed.xml')

    def export_replay(self):
        # Prefer the stored file: it may carry ghost participations from merge_replay_data.
        filepath, filename = contest_replay_data_path(self.object)
        if os.path.exists(filepath):
            with open(filepath, 'rb') as f:
                response = HttpResponse(f.read(), content_type='application/json')
        else:
            response = JsonResponse(build_contest_replay_data(self.object),
                                    json_dumps_params={'separators': (',', ':')})
        return self.attachment(response, filename)


class ContestMossMixin(ContestMixin, PermissionRequiredMixin):
    permission_required = 'judge.moss_contest'
    permission_denied_message = _('You are not allowed to run MOSS.')

    def get_object(self, queryset=None):
        contest = super().get_object(queryset)
        if settings.MOSS_API_KEY is None or not contest.is_editable_by(self.request.user):
            raise Http404()
        return contest


class ContestMossView(ContestMossMixin, TitleMixin, DetailView):
    template_name = 'contest/moss.html'

    def get_title(self):
        return _('%s MOSS Results') % self.object.name

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)

        problems = list(map(attrgetter('problem'), self.object.contest_problems.order_by('order')
                                                              .select_related('problem')))
        languages = list(map(itemgetter(0), ContestMoss.LANG_MAPPING))

        results = ContestMoss.objects.filter(contest=self.object)
        moss_results = defaultdict(list)
        for result in results:
            moss_results[result.problem].append(result)

        for result_list in moss_results.values():
            result_list.sort(key=lambda x: languages.index(x.language))

        context['languages'] = languages
        context['has_results'] = results.exists()
        context['moss_results'] = [(problem, moss_results[problem]) for problem in problems]

        return context

    def post(self, request, *args, **kwargs):
        self.object = self.get_object()
        status = run_moss.delay(self.object.key)
        return redirect_to_task_status(
            status, message=_('Running MOSS for %s...') % (self.object.name,),
            redirect=reverse('contest_moss', args=(self.object.key,)),
        )


class ContestMossDelete(ContestMossMixin, SingleObjectMixin, View):
    def post(self, request, *args, **kwargs):
        self.object = self.get_object()
        ContestMoss.objects.filter(contest=self.object).delete()
        return HttpResponseRedirect(reverse('contest_moss', args=(self.object.key,)))


class ContestTagDetailAjax(DetailView):
    model = ContestTag
    context_object_name = 'tag'
    template_name = 'contest/tag-ajax.html'


class ContestTagDetail(TitleMixin, ContestTagDetailAjax):
    template_name = 'contest/tag.html'

    def get_title(self):
        return _('Contest tag: %s') % self.object.name


class CreateContest(PermissionRequiredMixin, TitleMixin, CreateView):
    template_name = 'contest/create.html'
    model = Contest
    form_class = ContestForm
    permission_required = 'judge.add_contest'
    permission_denied_message = _('You are not allowed to create contests.')

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['user'] = self.request.user
        return kwargs

    def get_initial(self):
        return {**super().get_initial(), 'authors': [self.request.profile]}

    def get_title(self):
        return _('Create new contest')

    def get_content_title(self):
        return _('Create new contest')

    def get_contest_problem_formset(self):
        if self.request.POST:
            return ProposeContestProblemFormSet(self.request.POST, form_kwargs={'user': self.request.user})
        return ProposeContestProblemFormSet(form_kwargs={'user': self.request.user})

    def get_context_data(self, **kwargs):
        data = super().get_context_data(**kwargs)
        data['contest_problem_formset'] = self.get_contest_problem_formset()
        return data

    def save_contest_form(self, form):
        self.object = form.save()
        if 'authors' not in form.fields:
            self.object.authors.add(self.request.profile)
        self.object.save()

    def post(self, request, *args, **kwargs):
        self.object = None
        form = self.get_form()
        form_set = self.get_contest_problem_formset()
        if form.is_valid() and form_set.is_valid():
            if settings.VNOJ_OFFICIAL_CONTEST_MODE:
                form.instance.push_announcements = True
                form.instance.disallow_virtual = True
            with revisions.create_revision(atomic=True):
                self.save_contest_form(form)
                for problem in form_set.save(commit=False):
                    problem.contest = self.object
                    problem.save()

                revisions.set_comment(_('Created on site'))
                revisions.set_user(self.request.user)
            on_new_contest.delay(self.object.key)
            return HttpResponseRedirect(self.get_success_url())
        else:
            return self.render_to_response(self.get_context_data(*args, **kwargs))

    def dispatch(self, request, *args, **kwargs):
        try:
            return super().dispatch(request, *args, **kwargs)
        except PermissionDenied as e:
            return generic_message(request, _('Permission denied'), e)


class EditContest(ContestMixin, LoginRequiredMixin, TitleMixin, UpdateView):
    template_name = 'contest/edit.html'
    model = Contest
    form_class = ContestForm

    def get_object(self, queryset=None):
        contest = super(EditContest, self).get_object(queryset)
        if not contest.is_editable_by(self.request.user):
            raise PermissionDenied(_('You are not allowed to edit this contest.'))
        return contest

    def get_form_kwargs(self):
        kwargs = super(EditContest, self).get_form_kwargs()
        if self.object.organization:
            kwargs['org_pk'] = self.object.organization.id

        kwargs['user'] = self.request.user
        return kwargs

    def get_title(self):
        return _('Editing contest {0}').format(self.object.name)

    def get_content_title(self):
        return mark_safe(escape(_('Editing contest %s')) % (
            format_html('<a href="{1}">{0}</a>', self.object.name,
                        reverse('contest_view', args=[self.object.key]))))

    def get_contest_problem_formset(self):
        if self.request.POST:
            return ProposeContestProblemFormSet(self.request.POST, instance=self.get_object(),
                                                form_kwargs={'user': self.request.user})
        return ProposeContestProblemFormSet(instance=self.get_object(), form_kwargs={'user': self.request.user})

    def get_context_data(self, **kwargs):
        data = super().get_context_data(**kwargs)
        data['contest_problem_formset'] = self.get_contest_problem_formset()
        data['contest_org'] = self.object.organization
        data['cross_org_problem_selection'] = settings.CROSS_ORGANIZATION_PROBLEM_SELECTION
        return data

    def post(self, request, *args, **kwargs):
        self.object = self.get_object()
        form = self.get_form()
        form_set = self.get_contest_problem_formset()

        if form.is_valid() and form_set.is_valid():
            with revisions.create_revision(atomic=True):
                form.save()
                problems = form_set.save(commit=False)

                for problem in form_set.deleted_objects:
                    problem.delete()

                for problem in problems:
                    problem.contest = self.object
                    problem.save()

                revisions.set_comment(_('Edited from site'))
                revisions.set_user(self.request.user)

                if any(f in form.changed_data for f in ('frozen_last_minutes', 'format_name')):
                    transaction.on_commit(rescore_contest.s(self.object.key).delay)

            return HttpResponseRedirect(self.get_success_url())
        else:
            return self.render_to_response(self.get_context_data(object=self.object))


class ContestDelete(LoginRequiredMixin, ContestMixin, SingleObjectMixin, View):
    def post(self, request, *args, **kwargs):
        contest = self.get_object()
        if not contest.is_editable_by(request.user):
            raise PermissionDenied(_('You are not allowed to delete this contest.'))
        if contest.ratings.exists():
            raise PermissionDenied(_('Rated contests cannot be deleted.'))
        contest.delete()
        return HttpResponseRedirect(reverse('contest_list'))


class ContestDataMixin(ContestMixin, LoginRequiredMixin):
    @cached_property
    def data_path(self):
        return os.path.join(settings.DMOJ_CONTEST_DATA_CACHE, '%s.zip' % self.object.id)

    def get_object(self, queryset=None):
        if not settings.DMOJ_CONTEST_DATA_DOWNLOAD:
            raise Http404()
        contest = super().get_object(queryset)
        if not contest.is_editable_by(self.request.user):
            raise PermissionDenied(_('You are not allowed to edit this contest.'))
        if not contest.ended:
            raise PermissionDenied(_('Please wait until the contest has ended to download data.'))
        return contest


class ContestPrepareData(ContestDataMixin, TitleMixin, SingleObjectMixin, FormView):
    title = gettext_lazy('Download contest data')
    template_name = 'contest/prepare-data.html'
    form_class = ContestDownloadDataForm

    @cached_property
    def _now(self):
        return timezone.now()

    @cached_property
    def can_prepare_data(self):
        return (
            self.object.data_last_downloaded is None or
            self.object.data_last_downloaded + settings.DMOJ_CONTEST_DATA_DOWNLOAD_RATELIMIT < self._now or
            not os.path.exists(self.data_path)
        )

    @cached_property
    def data_cache_key(self):
        return 'celery_status_id:contest_data_download_%s' % self.object.id

    @cached_property
    def in_progress_url(self):
        status_id = cache.get(self.data_cache_key)
        status = task_status_by_id(status_id).status if status_id else None
        return (
            self.build_task_url(status_id)
            if status in ('PENDING', 'PROGRESS', 'STARTED')
            else None
        )

    def build_task_url(self, status_id):
        return task_status_url_by_id(
            status_id,
            message=_('Preparing data for %s...') % (self.object.name,),
            redirect=reverse('contest_prepare_data', args=(self.object.key,)),
        )

    def form_valid(self, form):
        self.object.data_last_downloaded = self._now
        self.object.save()
        status = prepare_contest_data.delay(self.object.id, json.dumps(form.cleaned_data))
        cache.set(self.data_cache_key, status.id)
        return HttpResponseRedirect(self.build_task_url(status.id))

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['can_prepare_data'] = self.can_prepare_data
        context['can_download_data'] = os.path.exists(self.data_path)
        context['in_progress_url'] = self.in_progress_url
        context['ratelimit'] = settings.DMOJ_CONTEST_DATA_DOWNLOAD_RATELIMIT

        if not self.can_prepare_data:
            context['time_until_can_prepare'] = (
                settings.DMOJ_CONTEST_DATA_DOWNLOAD_RATELIMIT - (self._now - self.object.data_last_downloaded)
            )
        return context

    def get(self, request, *args, **kwargs):
        self.object = self.get_object()
        return super().get(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        self.object = self.get_object()
        if not self.can_prepare_data or self.in_progress_url is not None:
            raise PermissionDenied('You are not allowed to prepare new data.')
        return super().post(request, *args, **kwargs)


class ContestDownloadData(ContestDataMixin, SingleObjectMixin, View):
    def get(self, request, *args, **kwargs):
        self.object = self.get_object()

        if not os.path.exists(self.data_path):
            raise Http404()

        response = HttpResponse()

        if hasattr(settings, 'DMOJ_CONTEST_DATA_INTERNAL'):
            url_path = '%s/%s.zip' % (settings.DMOJ_CONTEST_DATA_INTERNAL, self.object.id)
        else:
            url_path = None
        add_file_response(request, response, url_path, self.data_path)

        response['Content-Type'] = 'application/zip'
        response['Content-Disposition'] = 'attachment; filename=%s-data.zip' % self.object.key
        return response


class ContestProblemMakePublic(LoginRequiredMixin, ContestMixin, SingleObjectMixin, View):
    def dispatch(self, request, *args, **kwargs):
        if request.method != 'POST':
            return HttpResponseForbidden()

        return super(ContestProblemMakePublic, self).dispatch(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        contest = self.get_object()

        if not contest.is_editable_by(request.user):
            raise PermissionDenied(_('You do not have permission to edit this contest.'))

        if not contest.ended:
            raise PermissionDenied(_('Problems can only be made public after the contest has ended.'))

        now = timezone.now()
        contest_problems = contest.contest_problems.prefetch_related('problem').all()
        for contest_problem in contest_problems:
            problem = contest_problem.problem
            # - users only require write permissions for **private** problems.
            # This is not a bug! As many users include
            # public problems in their contests, this allows them to make
            # other problems public without needing write permissions for everything.
            is_editable = problem.is_editable_by(request.user)

            if not problem.is_public:
                if not is_editable:
                    raise PermissionDenied(_('You do not have permission to edit this problem.'))
                problem.is_public = True
                problem.date = now
                problem.save(update_fields=['is_public', 'date'])
                rescore_problem.delay(problem.id)

            if is_editable:
                Solution.objects.filter(problem=problem, is_public=False).update(is_public=True, publish_on=now)

        return HttpResponseRedirect(reverse('contest_view', args=(contest.key,)))


class ContestProblemSetSource(LoginRequiredMixin, ContestMixin, SingleObjectMixin, View):
    def dispatch(self, request, *args, **kwargs):
        if request.method != 'POST':
            return HttpResponseForbidden()

        return super(ContestProblemSetSource, self).dispatch(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        if not request.user.is_superuser:
            raise PermissionDenied()

        contest = self.get_object()
        Problem.objects.filter(contests__contest=contest, source='').update(source='c:%s' % contest.key)
        return HttpResponseRedirect(reverse('contest_view', args=(contest.key,)))
