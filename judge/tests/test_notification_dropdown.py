from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from judge.models import Notification, Profile

P = Notification.Priority


class NotificationDropdownTestCase(TestCase):
    def setUp(self):
        user = get_user_model().objects.create_user(username='user', password='pw')
        profile = Profile.objects.create(user=user)
        for title, priority in [('d0', P.DEFAULT), ('t0', P.TICKET), ('d1', P.DEFAULT), ('c0', P.CONTEST_ANNOUNCEMENT),
                                ('d2', P.DEFAULT), ('t1', P.TICKET), ('d3', P.DEFAULT)]:
            Notification.objects.create(recipient=profile, title=title, priority=priority)
        Notification.objects.create(recipient=profile, title='read', priority=P.CONTEST_ANNOUNCEMENT, read=True)
        self.client.login(username='user', password='pw')
        self.url = reverse('notification_ajax')

    def get(self, **params):
        return self.client.get(self.url, {'status': 'unread', **params}).json()

    def titles(self, data):
        return [n['title'] for n in data['notifications']]

    def test_top_five_priority_then_newest(self):
        self.assertEqual(self.titles(self.get()), ['c0', 't1', 't0', 'd3', 'd2'])

    def test_mark_shown_read(self):
        shown = [n['id'] for n in self.get()['notifications']]
        resp = self.client.post(reverse('notification_mark_read'), {'ids': shown})
        self.assertEqual(resp.json()['unread_count'], 2)
        self.assertEqual(self.titles(self.get()), ['d1', 'd0'])

    def test_mark_shown_read_invalid_id(self):
        resp = self.client.post(reverse('notification_mark_read'), {'ids': ['x']})
        self.assertEqual(resp.status_code, 400)

    def test_notification_queries(self):
        with CaptureQueriesContext(connection) as ctx:
            self.client.get(self.url, {'status': 'unread'})
        queries = [q['sql'] for q in ctx.captured_queries if 'judge_notification' in q['sql']]
        self.assertEqual(len(queries), 2)
