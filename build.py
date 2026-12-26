"""Build a self-contained archive index and retain the original briefing files."""
import argparse
from datetime import date
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import shutil
from urllib.parse import quote

ROOT = Path(__file__).resolve().parent


class StaticBrief(HTMLParser):
    """Read slide boundaries and visible text without executing the document."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title = ''
        self.sections = []
        self.heading = ''
        self.in_title = False
        self.deck_meta = {}
        self.deck_slides = []
        self.ignored = None
        self.parts = []
        self.lines = []

    def line(self):
        line = ' '.join(''.join(self.parts).split())
        if line:
            self.lines.append(line)
        self.parts.clear()

    def section(self):
        self.line()
        if self.heading or self.lines:
            self.sections.append((self.heading, self.lines))
        self.heading = ''
        self.lines = []

    def handle_starttag(self, tag, attrs):
        if self.ignored:
            return
        fields = dict(attrs)
        if tag == 'html' and fields.get('data-deck') == 'numbered':
            self.deck_meta = fields
        if self.deck_meta and tag == 'section' and 'slide' in fields.get('class', '').split():
            number = len(self.deck_slides) + 1
            if fields.get('id') != f's-{number}':
                raise ValueError(f'번호형 슬라이드의 앵커를 확인하세요: s-{number}')
            self.deck_slides.append(dict(title=fields.get('aria-label', str(number))))
        if tag in ('script', 'style', 'noscript', 'template', 'svg'):
            self.ignored = tag
        elif tag == 'title':
            self.in_title = True
        elif tag in ('h1', 'h2', 'section') or 'slide' in (dict(attrs).get('class') or '').split():
            self.section()
        elif tag in ('p', 'li', 'br', 'div', 'article'):
            self.line()

    def handle_endtag(self, tag):
        if self.ignored:
            if self.ignored == tag:
                self.ignored = None
            return
        if tag == 'title':
            self.in_title = False
        elif tag in ('h1', 'h2'):
            self.heading = ' '.join(''.join(self.parts).split())
            self.parts.clear()
        elif tag in ('p', 'li', 'div', 'h3', 'h4', 'tr', 'article'):
            self.line()

    def handle_data(self, data):
        if self.in_title:
            self.title += data
        elif not self.ignored:
            self.parts.append(data)


class BriefNode:
    def __init__(self, tag='', attrs=()):
        self.tag = tag
        self.attrs = dict(attrs)
        self.children = []
        self.parts = []

    def text(self):
        return ' '.join(' '.join(self.parts + [c.text() for c in self.children]).split())

    def all(self, tag=None, class_name=None):
        found = []
        for child in self.children:
            if (tag is None or child.tag == tag) and (
                    class_name is None or class_name in child.attrs.get('class', '').split()):
                found.append(child)
            found.extend(child.all(tag, class_name))
        return found


class BriefTree(HTMLParser):
    """Keep the semantic article sections from the expanded weekly brief."""
    VOID = {'area','base','br','col','embed','hr','img','input','link','meta','param','source','track','wbr'}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = BriefNode('root')
        self.stack = [self.root]
        self.ignored = None

    def handle_starttag(self, tag, attrs):
        if self.ignored:
            return
        if tag in ('script', 'style', 'noscript', 'template', 'svg'):
            self.ignored = tag
            return
        node = BriefNode(tag, attrs)
        self.stack[-1].children.append(node)
        if tag not in self.VOID:
            self.stack.append(node)

    def handle_endtag(self, tag):
        if self.ignored:
            if self.ignored == tag:
                self.ignored = None
            return
        for pos in range(len(self.stack) - 1, 0, -1):
            if self.stack[pos].tag == tag:
                del self.stack[pos:]
                break

    def handle_data(self, data):
        if not self.ignored:
            self.stack[-1].parts.append(data)


def expanded_brief(source, path):
    tree = BriefTree()
    tree.feed(source)
    root = tree.root
    groups = [n for n in root.all('section', 'group')]
    if not groups:
        return None

    def text(node, tag=None, cls=None, default=''):
        found = node.all(tag, cls)
        return found[0].text() if found else default

    h1 = root.all('h1')
    title = h1[0].text() if h1 else path.stem
    number = re.search(r'제\s*(\d+)\s*호|issue[-_ ]*(\d+)', title + ' ' + path.name, re.I)
    issue_no = next((n for n in number.groups() if n), '') if number else ''
    issue_no = str(int(issue_no)) if issue_no else ''
    meta_date = re.search(r'<meta\b[^>]*name=["\']briefing-date["\'][^>]*content=["\']([^"\']+)', source, re.I)
    if not meta_date:
        footer = re.search(r'<footer\b[^>]*>(.*?)</footer>', source, re.I | re.S)
        meta_date = re.search(r'(20\d{2})\.\s*(\d{1,2})\.\s*(\d{1,2})\.', footer.group(1) if footer else '', re.I)
        if not meta_date:
            meta_date = re.search(r'(20\d{2})\.\s*(\d{1,2})\.\s*(\d{1,2})\.', source)
        issue_date = f'{int(meta_date.group(1))}. {int(meta_date.group(2))}. {int(meta_date.group(3))}.' if meta_date else ''
    else:
        issue_date = meta_date.group(1)

    slides = [dict(kind='cover', label='표지', title=title, lead=f'제{issue_no}호', note=issue_date)]
    summary = next((n for n in root.all('section') if n.attrs.get('id') == 'summary'), None)
    if summary:
        bluf = summary.all('div', 'bluf')
        lines = bluf[0].all('li') if bluf else []
        slides.append(dict(kind='summary', label='주간 요약', title='이번 주 핵심 요지',
                           lines=[n.text() for n in lines]))

    for group in groups:
        articles = group.all('details', 'art')
        names = [text(a, 'span', 'lab') for a in articles]
        slides.append(dict(kind='group', label='주제 개관', title=text(group, 'h2'),
                           lead=text(group, 'p'), lines=names))
        for article in articles:
            marker = text(article, 'span', 'mark')
            label = text(article, 'span', 'lab')
            source_note = text(article, 'span', 'src')
            details = []
            for cls, heading in [('trend', '국내외 동향'), ('impl', '우리 군 시사점')]:
                section = article.all('section', cls)
                items = section[0].all('li') if section else []
                details.append([heading, [item.text() for item in items]])
            chain = article.all('section', 'chain')
            chain_lines = []
            if chain:
                for item in chain[0].all('li'):
                    cap = text(item, 'span', 'cap')
                    link = text(item, 'a', 'tt')
                    if cap or link:
                        chain_lines.append(' · '.join(x for x in (cap, link) if x))
            details.append(['아카이브 연계 추이', chain_lines])
            trendline = article.all('p', 'trendline')
            details.append(['추이', [trendline[0].text()] if trendline else []])
            slides.append(dict(kind='article', label=text(group, 'h2'), title=label,
                               article=int(marker) if marker.isdecimal() else marker,
                               lead=text(article, 'p', 'one'), note=source_note, detail=details))

    closing = next((n for n in root.all('section') if n.attrs.get('id') == 'closing'), None)
    if closing:
        policies = closing.all('ol', 'recs')
        if policies:
            slides.append(dict(kind='list', label='종합 브리핑', title='우리 군 정책 과제',
                               lines=[n.text() for n in policies[0].all('li')]))
        watches = closing.all('div', 'watch')
        if watches:
            pairs = []
            for item in watches[0].all('li'):
                time = text(item, 'time')
                detail = text(item, 'span')
                pairs.append([time, detail])
            slides.append(dict(kind='list', label='종합 브리핑', title='주요 일정', pairs=pairs))

    return dict(title=title, issue=issue_no, date=issue_date, author='', scope='', slides=slides)


def structured(data):
    meta = data['META']
    groups = data['GROUPS']
    slides = [dict(kind='cover', label='표지', title=meta['title'], lead=meta['issue'], note=meta.get('scope', '')),
              dict(kind='summary', label='주간 요약', title='이번 주 핵심 요지', lines=data['BLUF'])]
    for group in groups:
        articles = [(n, data['A'][str(n)]) for n in group['items']]
        slides.append(dict(kind='group', label='유형 ' + group['code'], title=group['name'],
                           lead=group['msg'], lines=[data.get('LABELS', {}).get(str(n), a['label']) for n, a in articles]))
        for n, a in articles:
            slides.append(dict(kind='article', label=group['short'], title=a['label'], lead=a['one'],
                               note=a.get('src', ''), article=n, detail=[
                                   ['국내외 동향', a.get('trend', [])], ['우리 군 시사점', a.get('impl', [])],
                                   ['아카이브 연계 추이', [f'제{r[0]}호 · {r[1]} · {r[2]}' for r in a.get('related', [])]],
                                   ['추이', [a['trendline']] if a.get('trendline') else []]]))
    for key, title in [('RECOMMEND', '우리 군 정책 과제'), ('WATCH', '주요 일정')]:
        if data.get(key):
            slides.append(dict(kind='list', label='종합 브리핑', title=title, pairs=data[key]))
    return dict(title=meta['title'], issue=str(meta['no']), date=meta.get('date', ''), author=meta.get('author', ''),
                scope=meta.get('scope', ''), slides=slides)


def read_issue(path):
    source = path.read_text(encoding='utf-8-sig')
    match = re.search(r'\bconst\s+D\s*=\s*(?=\{)', source)
    data = None
    if match:
        try:
            data, _ = json.JSONDecoder().raw_decode(source[match.end():])
        except ValueError:
            pass
    if isinstance(data, dict) and all(k in data for k in ('META','GROUPS','A','BLUF')):
        issue = structured(data)
    else:
        issue = expanded_brief(source, path)
    if issue is None:
        doc = StaticBrief()
        doc.feed(source)
        doc.close()
        doc.section()
        title = doc.title.strip() or path.stem
        number = re.search(r'제\s*(\d+)\s*호|issue[-_ ]*(\d+)', title + ' ' + path.name, re.I)
        issue_no = next((n for n in number.groups() if n), '') if number else ''
        if doc.deck_meta and doc.deck_slides:
            issue = dict(title=title, issue=doc.deck_meta.get('data-issue', issue_no),
                         date=doc.deck_meta.get('data-date', ''), scope=doc.deck_meta.get('data-scope', ''),
                         slides=doc.deck_slides, numberedDeck=True)
        else:
            slides = [dict(kind='cover', label='표지', title=title)]
            slides.extend(dict(kind='list', label='본문', title=heading or title, lines=lines)
                          for heading, lines in doc.sections if lines or (heading and heading != title))
            if len(slides) == 1:
                slides[0]['lead'] = '원본 HTML에서 브리핑을 열 수 있습니다.'
            issue = dict(title=title, issue=issue_no, date='', author='', scope='', slides=slides)
    issue['file'] = 'briefings/' + quote(path.name)
    issue['title'] = re.sub(
        rf'\s*제\s*{re.escape(issue["issue"])}\s*호\s*$', '', issue['title']
    ).strip()
    if not issue.get('date'):
        footer = re.search(r'<footer\b[^>]*>(.*?)</footer>', source, re.I | re.S)
        footer_date = re.search(
            r'(20\d{2})\.\s*(\d{1,2})\.\s*(\d{1,2})\.',
            footer.group(1) if footer else '',
        )
        if footer_date:
            year, month, day = map(int, footer_date.groups())
            issue['date'] = f'{year}. {month}. {day}.'
    infographic = path.with_name(path.stem + '-infographic.png')
    if infographic.is_file():
        issue['infographic'] = 'briefings/' + quote(infographic.name)
    comic_meta = path.with_name(path.stem + '-comic.json')
    if comic_meta.is_file():
        try:
            comic = json.loads(comic_meta.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            comic = {}
        if isinstance(comic, dict):
            slides = [src for src in comic.get('slides', [])
                      if isinstance(src, str) and src.startswith('https://lh3.googleusercontent.com/')]
            title = str(comic.get('title', '')).strip()
            album = str(comic.get('album', '')).strip()
            if title and album and slides:
                issue['comicTitle'] = title
                issue['comicAlbum'] = album
                issue['comic'] = slides
    issue['id'] = path.name
    return issue


def sort_key(issue):
    match = re.search(r'(20\d{2})\D+(\d{1,2})\D+(\d{1,2})', issue['date'] or issue['id'])
    day = date(*map(int, match.groups())).toordinal() if match else 0
    return (int(issue['issue']) if issue['issue'].isdecimal() else -1, day, issue['id'])


def build(out):
    out = out.resolve()
    src = ROOT / 'briefings'
    if out in (ROOT, src) or src in out.parents or out in ROOT.parents:
        raise ValueError('별도 출력 폴더를 지정하세요.')
    paths = [p for p in src.iterdir() if p.is_file() and p.suffix.lower() in ('.html','.htm')]
    issues = sorted([read_issue(p) for p in paths], key=sort_key, reverse=True)
    out.mkdir(parents=True, exist_ok=True)
    shutil.copytree(src, out / 'briefings', dirs_exist_ok=True)
    template = (ROOT / 'viewer' / 'index.html').read_text(encoding='utf-8')
    payload = json.dumps(issues, ensure_ascii=False).replace('<', r'\u003c')
    (out / 'index.html').write_text(template.replace('__BRIEFINGS__', payload), encoding='utf-8')
    print(f'{len(issues)}개 브리핑 · {sum(len(i["slides"]) for i in issues)}장')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--out', type=Path, default=ROOT / 'dist')
    build(parser.parse_args().out)
