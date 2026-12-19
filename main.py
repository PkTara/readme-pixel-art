import re
import os
import sys
import time
import random
import subprocess
from enum import Enum

import yaml
from github import Github

import src.selftest as selftest

CANVAS_FILE = './drawings/current.txt'
LAST_PAINTS_FILE = './data/last_paints.txt'
MAX_PUSH_ATTEMPTS = 10


class Action(Enum):
    UNKNOWN = 0
    PAINT = 1
    RIBBET = 2
    NEW_CANVAS = 3

palette = {
    'w': {"name": "white",  "hex": "#ffffff"},
    'n': {"name": "black",  "hex": "#000000"},
    'a': {"name": "grey",   "hex": "#9e9e9e"},
    'r': {"name": "red",    "hex": "#e53935"},
    'o': {"name": "orange", "hex": "#fb8c00"},
    'y': {"name": "yellow", "hex": "#fdd835"},
    'g': {"name": "green",  "hex": "#43a047"},
    'c': {"name": "cyan",   "hex": "#00acc1"},
    'b': {"name": "blue",   "hex": "#1e88e5"},
    'p': {"name": "purple", "hex": "#8e24aa"},
    'k': {"name": "pink",   "hex": "#f06292"},
    'u': {"name": "brown",  "hex": "#6d4c41"},
}

palette_inv = {color["name"] : code for code, color in palette.items() }



def replace_text_between(original_text, marker, replacement_text):
    """Replace text between `marker['begin']` and `marker['end']` with `replacement`"""
    delimiter_a = marker['begin']
    delimiter_b = marker['end']

    if original_text.find(delimiter_a) == -1 or original_text.find(delimiter_b) == -1:
        return original_text

    leading_text = original_text.split(delimiter_a)[0]
    trailing_text = original_text.split(delimiter_b)[1]

    return leading_text + delimiter_a + replacement_text + delimiter_b + trailing_text


def load_settings():
    with open('./data/settings.yaml', 'r') as settings_file:
        return yaml.load(settings_file, Loader=yaml.FullLoader)


def read_canvas():
    with open(CANVAS_FILE, 'r') as canvas_file:
        return canvas_file.read().splitlines()


def write_canvas(canvas):
    with open(CANVAS_FILE, 'w') as canvas_file:
        canvas_file.write("\n".join(canvas))


def read_last_paints():
    """Paints for the current canvas, newest first, as (pixel, colour, author)"""
    if not os.path.exists(LAST_PAINTS_FILE):
        return []
    with open(LAST_PAINTS_FILE, 'r') as paints_file:
        return [tuple(line.split()) for line in paints_file.read().splitlines() if line.strip()]


def add_last_paint(pixel, color, author):
    paints = [(pixel, color, author)] + read_last_paints()
    with open(LAST_PAINTS_FILE, 'w') as paints_file:
        paints_file.write("".join(" ".join(paint) + "\n" for paint in paints))


def clear_last_paints():
    open(LAST_PAINTS_FILE, 'w').close()


def last_paints_md(count):
    output = "\n| Pixel | Colour | Painted by |\n| :---: | :----- | :--------- |\n"
    for pixel, color, author in read_last_paints()[:count]:
        output += f'| `{pixel}` | <img src="./img/{color}.svg" width=14 height=14> {color} | [{author}](https://github.com/{author.lstrip("@")}) |\n'
    return output + "\n"


def update_board():
    canvas = read_canvas()
    square_md = '<a href="{issue_link}"><img src="./img/{color}.svg" width=28 height=28></a>'
    base_issue_link = "https://github.com/PkTara/readme-pixel-art/issues/new?template=paint-pixel.yaml&title=Pixel%3A+Paint+{coord}"

    output = ""
    for i, row in enumerate(canvas):
        for j, char in enumerate(row):
            letter_coord = chr( ord('A') + j )
            pixel_coord = letter_coord + str(i + 1)

            link = base_issue_link.format(coord=pixel_coord)
            output += square_md.format(color=palette[char]["name"], issue_link=link)
        output += "<br>\n"

    settings = load_settings()

    with open("./README.md", "r") as readme:
        new_readme = replace_text_between(readme.read(), settings["markers"]["board"], output)

    new_readme = replace_text_between(new_readme, settings["markers"]["last_paints"],
                                      last_paints_md(settings["misc"]["max_last_paints"]))

    with open("./README.md", "w") as readme:
        readme.write(new_readme)


def parse_issue(issue):
    """Parse issue title and return a tuple with (action, <move>)"""
    title = issue.title.strip()
    body = issue.body

    if title.lower() == 'pixel: ribbet!':
        return (Action.RIBBET, None)

    if title.lower() == 'pixel: new canvas':
        return (Action.NEW_CANVAS, None)

    if title.lower().startswith('pixel: paint'):
        # The whole title has to be one coordinate, so "B2 and C3" is refused
        match = re.fullmatch(r'Pixel: Paint ([A-Z])(\d+)', title, re.I)
        coord = (match.group(1).upper(), int(match.group(2))) if match else None

        match = re.search(r'###\s*Colou?r\s*\n+\s*([^\n]+)', body or '', re.I)
        color = match.group(1).split()[-1].lower() if match else None
        if color not in palette_inv:
            color = None

        return (Action.PAINT, {"coord": coord, "color": color})

    return (Action.UNKNOWN, None)


def git(*args):
    return subprocess.run(['git', *args], capture_output=True, text=True)


def commit_with_retry(apply_changes, message):
    """Apply the changes on top of the latest commit and push. If someone else
    pushed in the meantime, start again from their commit."""
    branch = os.environ.get('GITHUB_REF_NAME') or git('rev-parse', '--abbrev-ref', 'HEAD').stdout.strip()

    for attempt in range(1, MAX_PUSH_ATTEMPTS + 1):
        git('fetch', 'origin', branch)
        git('reset', '--hard', f'origin/{branch}')

        apply_changes()

        git('add', '-A')
        if git('diff', '--cached', '--quiet').returncode == 0:
            return True  # nothing changed, e.g. same colour painted again

        git('commit', '-m', message)
        push = git('push', 'origin', f'HEAD:{branch}')
        if push.returncode == 0:
            return True

        print(f'Push attempt {attempt} rejected:\n{push.stderr}', file=sys.stderr)
        time.sleep(random.uniform(1, 3) * attempt)

    return False


def save(commit, apply_changes, message):
    if commit is None:
        apply_changes()
        return True
    return commit(apply_changes, message)


def refuse(issue, comment, reason):
    issue.create_comment(comment)
    issue.edit(state='closed')
    return (False, reason)


def main(issue, issue_author, repo_owner, commit=None):
    action = parse_issue(issue)
    settings = load_settings()
    comments = settings['comments']
    message = f'{issue.title.strip()} by {issue_author}'

    if action[0] == Action.RIBBET:
        issue.create_comment(comments['frog_ribbet'].format(author=issue_author))
        issue.edit(state="closed")
        return (True, "")

    if action[0] == Action.PAINT:
        coord = action[1]["coord"]
        color = action[1]["color"]
        canvas = read_canvas()

        if coord is None:
            return refuse(issue, comments['paint_square_WRONG_COORD'].format(author=issue_author),
                          'ERROR: Wrong coord format')

        letter, number = coord
        x, y = ord(letter) - ord('A'), number - 1

        # Check both ends: a row of 0 would give y = -1, which Python reads as the last row
        if not (0 <= y < len(canvas) and 0 <= x < len(canvas[y])):
            return refuse(issue, comments['paint_square_WRONG_COORD'].format(author=issue_author),
                          'ERROR: Pixel is outside the canvas')

        if color is None:
            return refuse(issue, comments['paint_square_WRONG_COLOR'].format(author=issue_author),
                          'ERROR: Wrong color format')

        def paint():
            # Read the canvas again: on a retry the files have been reset to someone else's commit
            canvas = read_canvas()
            row = list(canvas[y])
            row[x] = palette_inv[color]
            canvas[y] = "".join(row)
            write_canvas(canvas)
            add_last_paint(letter + str(number), color, issue_author)
            update_board()

        if not save(commit, paint, message):
            return refuse(issue, comments['save_failed'].format(author=issue_author),
                          'ERROR: Could not push the pixel')

        # Only say it worked once it's actually saved
        issue.create_comment(comments['paint_square'].format(
            author=issue_author,
            square=letter + str(number),
            color=color,
        ))
        issue.edit(state='closed')
        return (True, "")

    if action[0] == Action.NEW_CANVAS:
        if os.path.exists(CANVAS_FILE) and issue_author != repo_owner:
            return refuse(issue, comments['invalid_new_canvas'].format(author=issue_author),
                          'ERROR: A current drawing is in progress. Only the repo owner can start a new game')

        width = settings['canvas']['width']
        height = settings['canvas']['height']

        def new_canvas():
            write_canvas(["w" * width for _ in range(height)])
            clear_last_paints()
            update_board()

        if not save(commit, new_canvas, message):
            return refuse(issue, comments['save_failed'].format(author=issue_author),
                          'ERROR: Could not push the new canvas')

        issue.create_comment(comments['successful_new_canvas'].format(author=issue_author))
        issue.edit(state='closed')
        return (True, "")

    issue.create_comment(comments['unknown_command'].format(author=issue_author))
    issue.edit(state='closed', labels=['Invalid'])
    return (False, 'ERROR: Unknown action')


if __name__ == '__main__':
    if len(sys.argv) >= 2 and sys.argv[1] == '--self-test':
        failed = selftest.run(main)
        sys.exit(1 if failed else 0)

    repo = Github(os.environ['GITHUB_TOKEN']).get_repo(os.environ['GITHUB_REPOSITORY'])
    issue = repo.get_issue(number=int(os.environ['ISSUE_NUMBER']))
    issue_author = '@' + issue.user.login
    repo_owner = '@' + os.environ['REPOSITORY_OWNER']

    ret, reason = main(issue, issue_author, repo_owner, commit=commit_with_retry)

    if ret == False:
        sys.exit(reason)
