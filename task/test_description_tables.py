"""Tables in a task description (and in meeting minutes, which use the same cleaner) are kept."""
import datetime

from django.contrib.auth.models import User
from django.test import Client, TestCase

from meetings.richtext import _Blocks, rich_html
from task.api_serializers import TaskSerializer
from task.forms import TaskForm
from task.models import Task

# The kind of table that is pasted from the job page (with its classes and styles)
PASTED = ('<h3>Std Waste</h3><table class="table table-sm" style="width:100%" onclick="x()">'
          '<thead><tr><th style="color:red">Printed_waste</th><th>Trim_waste</th></tr></thead>'
          '<tbody><tr><td class="x">5.84Kg</td><td>4.30Kg</td></tr>'
          '<tr><td colspan="2" width="99">Total <strong>10.14Kg</strong></td></tr></tbody></table>')


class CleanerTests(TestCase):
    def test_the_structure_is_kept_and_everything_else_is_dropped(self):
        html = rich_html(PASTED)
        for kept in ('<table>', '<thead>', '<tbody>', '<tr>', '<th>Printed_waste</th>', '<td>5.84Kg</td>',
                     '<td colspan="2">', '<strong>10.14Kg</strong>'):
            self.assertIn(kept, html)
        for dropped in ('class=', 'style=', 'onclick', 'width='):
            self.assertNotIn(dropped, html)

    def test_cells_no_longer_run_together(self):
        self.assertNotIn('Printed_wasteTrim_waste', rich_html(PASTED))

    def test_a_bad_span_is_dropped(self):
        html = rich_html('<table><tr><td colspan="9999">a</td><td rowspan="x">b</td></tr></table>')
        self.assertIn('<td>a</td>', html)
        self.assertIn('<td>b</td>', html)

    def test_a_table_alone_is_still_read_as_html(self):
        self.assertTrue(rich_html('<table><tr><td>a &amp; b</td></tr></table>').startswith('<table>'))

    def test_a_script_inside_a_cell_is_still_removed(self):
        html = rich_html('<table><tr><td>ok<script>alert(1)</script><img src=x onerror="y()"></td></tr></table>')
        self.assertEqual(html, '<table><tr><td>ok</td></tr></table>')


class PdfTests(TestCase):
    def blocks(self, html):
        parser = _Blocks()
        parser.feed(rich_html(html))
        parser.close()
        return [markup for markup, *_ in parser.blocks]

    def test_each_row_is_one_line_with_its_cells_separated(self):
        lines = self.blocks(PASTED)
        self.assertIn('<b>Printed_waste</b> | <b>Trim_waste</b>', lines)
        self.assertIn('5.84Kg | 4.30Kg', lines)
        self.assertIn('Total <b>10.14Kg</b>', lines)


class TaskPageTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.boss = User.objects.create_user('tblboss', 'a@example.com', 'x')

    def test_a_pasted_table_survives_saving_and_is_shown(self):
        form = TaskForm({'taskname': 'TBLTEST', 'description': PASTED, 'priority': 'LOW',
                         'task_alloted_to': self.boss.pk,
                         'target_date': (datetime.date.today() + datetime.timedelta(days=2)).strftime('%d/%m/%Y')})
        self.assertTrue(form.is_valid(), form.errors)
        task = form.save(commit=False)
        task.createdby = self.boss
        task.save()
        self.assertIn('<td>5.84Kg</td>', Task.objects.get(pk=task.pk).description)
        client = Client()
        client.force_login(self.boss)
        page = client.get(f'/task/detail/{task.pk}/').content.decode()
        self.assertIn('<th>Printed_waste</th>', page)
        self.assertIn('<td>5.84Kg</td>', page)

    def test_the_api_keeps_it_too(self):
        data = {'taskname': 'TBLTEST api', 'description': PASTED, 'priority': 'LOW', 'task_alloted_to': self.boss.pk,
                'target_date': (datetime.datetime.now() + datetime.timedelta(days=2)).isoformat()}
        serializer = TaskSerializer(data=data)
        self.assertTrue(serializer.is_valid(), serializer.errors)
        self.assertIn('<td>5.84Kg</td>', serializer.validated_data['description'])
