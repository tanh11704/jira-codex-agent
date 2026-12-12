"""Merging Maven acceptance commands into one run and reading the outcome per command."""
import os
import time

from jira_codex_agent.verify import batch


def test_commands_for_the_same_module_and_flags_are_merged():
    commands = ["cd apps/core && ./mvnw -o -q -Dtest='ApiTests#a' test",
                "cd apps/core && ./mvnw -o -q -Dtest='ApiTests#b+c,ServiceTests' test",
                "cd apps/core && ./mvnw -o -q -Dtest='ServiceTests#d' test",
                "cd apps/core && ./mvnw -q -Dtest='Other#x' test",  # other flags: its own run
                'pnpm test:web a.test.tsx',
                "./mvnw -Dtest='A#x' test && rm -rf /"]
    groups, singles = batch.plan(commands)
    assert len(groups) == 1
    assert groups[0].command == "cd apps/core && ./mvnw -o -q '-Dtest=ApiTests#a+b+c,ServiceTests' test"
    assert [member.command for member in groups[0].members] == commands[:3]
    assert singles == commands[4:] + [commands[3]]


def test_exclusions_and_regex_selections_are_left_alone():
    assert batch.parse("mvn -Dtest='!Slow*' test") is None
    assert batch.parse("mvn -Dtest='%regex[.*Api.*]' test") is None
    assert batch.parse('mvn test') is None
    assert batch.parse('mvn -Dtest=A -Dtest=B test') is None


def report(root, name, cases):
    folder = root / 'target' / 'surefire-reports'
    folder.mkdir(parents=True, exist_ok=True)
    body = ''.join(f'<testcase classname="{cls}" name="{method}">{extra}</testcase>' for cls, method, extra in cases)
    (folder / f'TEST-{name}.xml').write_text(f'<testsuite>{body}</testsuite>')


def test_verdicts_come_from_the_reports(tmp_path):
    since = time.time() - 1
    report(tmp_path, 'api', [('com.x.ApiTests', 'a()', ''), ('com.x.ApiTests', 'b', '<failure/>'),
                             ('com.x.ApiTests', 'p(String)[1]', ''), ('com.x.ApiTests', 'p(String)[2]', '<error/>')])
    report(tmp_path, 'svc', [('com.x.ServiceTests$Nested', 'c', '')])
    results = batch.outcomes(tmp_path, since)
    _, _, selectors = batch.parse("mvn -Dtest='ApiTests#a,ServiceTests' test")
    assert batch.verdict(batch.Member('', selectors), results) is True
    _, _, selectors = batch.parse("mvn -Dtest='ApiTests#a+b' test")
    assert batch.verdict(batch.Member('', selectors), results) is False
    _, _, selectors = batch.parse("mvn -Dtest='ApiTests#p' test")  # every parameterized case must pass
    assert batch.verdict(batch.Member('', selectors), results) is False
    _, _, selectors = batch.parse("mvn -Dtest='ApiTests#missing' test")
    assert batch.verdict(batch.Member('', selectors), results) is None


def test_reports_from_an_earlier_run_are_ignored(tmp_path):
    report(tmp_path, 'old', [('ApiTests', 'a', '')])
    old = time.time() - 60
    os.utime(tmp_path / 'target/surefire-reports/TEST-old.xml', (old, old))
    assert batch.outcomes(tmp_path, time.time() - 1) == {}
