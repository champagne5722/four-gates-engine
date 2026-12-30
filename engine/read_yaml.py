"""只用標準函式庫讀懂 YAML 的結構，讓引擎分得出一個設定寫在哪個工作、哪個步驟底下。

只回傳三種東西：對照（dict）、清單（list）、文字（str）；數字、true、空值也都是文字，因為流程檔只需要比對文字。
讀不懂就丟出 YamlError 並附上行號，絕不猜。GitHub 本來就不接受的寫法（同一個名稱寫兩次、一個檔放好幾份內容）也算讀不懂。
"""
import re

BLANK = re.compile(r"[ \t\n]*")
REST = re.compile(r"[^\n]*")
MARKER = re.compile(r"^(?:---|\.\.\.)(?=[ \t\n]|\Z)", re.MULTILINE)
PROPERTY = re.compile(r"(?:&([^\s,\[\]{}]+)|!(?:<[^>\n]*>|[^\s,\[\]{}]*))(?=[\s,\[\]{}]|\Z)[ \t]*")
ALIAS = re.compile(r"\*([^\s,\[\]{}]+)")
COLON = re.compile(r"[ \t]*:(?=[ \t\n]|\Z)")
HEADER = re.compile(r"([|>])([+-]?)([1-9]?)([+-]?)[ \t]*(?:(?<=[ \t])#[^\n]*)?(?:\n|\Z)")
SINGLE = re.compile(r"'((?:[^']|'')*)'")
DOUBLE = re.compile(r'"((?:[^"\\]|\\.)*)"', re.DOTALL)
FOLD = r"(?:(?<![ \t])|(?<=\\[ \t]))[ \t]*\n[ \t\n]*"
ESCAPE = re.compile(r"\\(\n[ \t]*|x[0-9a-fA-F]{2}|u[0-9a-fA-F]{4}|U[0-9a-fA-F]{8}|.)|" + FOLD)
ESCAPES = {"0": "\0", "a": "\a", "b": "\b", "t": "\t", "\t": "\t", "n": "\n", "v": "\v", "f": "\f", "r": "\r", "e": "\x1b",
           " ": " ", '"': '"', "/": "/", "\\": "\\", "N": "\x85", "_": "\xa0", "L": "\u2028", "P": "\u2029"}
# 沒有引號的文字到哪裡結束：冒號加空白、空白加井號、換行；寫在 [] {} 裡面時還有逗號與括號。
STOP = {False: re.compile(r":(?=[ \t\n]|\Z)|[ \t]#|\n|\Z"), True: re.compile(r":(?=[\s,\[\]{}]|\Z)|[ \t]#|[,\[\]{}\n]|\Z")}


class YamlError(ValueError):
    def __init__(self, line):
        super().__init__("第 %d 行" % line)
        self.line = line


def fold(match):
    """換行接成一個空格；中間每多一個空行就多一個換行。"""
    return "\n" * (match.group(0).count("\n") - 1) or " "


class Reader:
    def __init__(self, text):
        # GitHub 用的讀取器把這幾種字元都當成換行。
        self.text = re.sub("\r\n|[\r\x85\u2028\u2029]", "\n", text[1:] if text.startswith("\ufeff") else text)
        self.pos, self.anchors = 0, {}

    # ---------- 位置 ----------

    def fail(self):
        raise YamlError(self.text.count("\n", 0, self.pos) + 1)

    def at(self, *starts):
        return self.text.startswith(starts, self.pos)

    def done(self):
        return self.pos >= len(self.text)

    def skip(self):
        """跳過空白、換行與註解；有換行時回傳 True。"""
        start = self.pos
        while True:
            self.pos = BLANK.match(self.text, self.pos).end()
            if not self.at("#"):
                return "\n" in self.text[start:self.pos]
            self.pos = REST.match(self.text, self.pos).end()

    def line_start(self):
        return self.text.rfind("\n", 0, self.pos) + 1

    def column(self):
        return self.pos - self.line_start()

    def sign(self, char):
        """- ? : 後面接空白才是記號，否則是文字的一部分。"""
        return self.at(char) and (self.pos + 1 >= len(self.text) or self.text[self.pos + 1] in " \t\n")

    # ---------- 整份 ----------

    def document(self):
        """一個檔只能有一份內容；開頭與結尾的 --- 和 ... 可有可無。"""
        marks = list(MARKER.finditer(self.text))
        if marks and marks[0].group(0) == "---":
            head = self.text[:marks[0].start()]
            if all(not line.strip() or line[0] in "%#" or line.lstrip().startswith("#") for line in head.split("\n")):
                self.text = re.sub(r"[^\n]", " ", head) + "   " + self.text[marks[0].end():]
                marks = marks[1:]
        if marks:
            tail, self.pos = self.text[marks[0].start():], marks[0].start()
            if not re.fullmatch(r"\.\.\.(?:\s+|#[^\n]*)*", tail):
                self.fail()
            self.text, self.pos = self.text[:marks[0].start()], 0
        value = self.block(-1, True)
        self.skip()
        return value if self.done() else self.fail()

    # ---------- 用縮排表示的寫法 ----------

    def block(self, parent, fresh, level=False):
        """讀一個值。parent 是上一層的縮排；fresh 代表這裡可以直接開始清單或對照；level 代表清單可以和上一層對齊。"""
        name = None
        while True:
            crossed = self.skip()
            fresh, column = fresh or crossed, self.column()
            if self.done() or (crossed and column <= parent and not self.belongs(parent, level)):
                return self.keep(name, "")
            if fresh and (self.sign("-") or self.sign("?") or self.is_key()):
                if "\t" in re.match(r"[ \t]*", self.text[self.line_start():self.pos]).group(0):
                    self.fail()  # 縮排不能用 Tab
                return self.keep(name, self.sequence(column) if self.sign("-") else self.mapping(column))
            found = PROPERTY.match(self.text, self.pos)
            if not found:
                break
            name, self.pos, fresh = found.group(1) or name, found.end(), False
        if self.at("|", ">"):
            return self.keep(name, self.literal(parent))
        return self.keep(name, self.flow_value(parent))

    def belongs(self, parent, level):
        """換行後和上一層對齊的內容，是不是上一層的值：清單可以；不是「名稱:」開頭的文字也可以。"""
        if self.column() < parent or self.sign("-"):
            return level and self.column() == parent
        return not (self.is_key() or self.sign("?") or self.sign(":"))

    def keep(self, name, value):
        if name:
            self.anchors[name] = value
        return value

    def next_entry(self, column):
        """同一層還有沒有下一項；排版對不起來就是讀不懂。"""
        self.skip()
        if self.done():
            return False
        here = self.column()
        if here > column or self.text[self.line_start():self.pos].strip(" "):
            self.fail()
        return here == column

    def sequence(self, column):
        items = []
        while self.sign("-"):
            self.pos += 1
            items.append(self.block(column, True))
            if not self.next_entry(column):
                break
        return items

    def mapping(self, column):
        pairs = []
        while True:
            start = self.pos
            if self.sign("?"):
                self.pos += 1
                key, value = self.block(column, True), ""
                if self.next_entry(column) and self.sign(":"):
                    self.pos += 1
                    value = self.block(column, True)
            else:
                key = self.key()
                if key is None:
                    self.fail()
                value = self.block(column, False, level=True)
            pairs.append((key, value, start))
            if not self.next_entry(column):
                return self.build(pairs)

    def key(self):
        """這一行是不是「名稱:」開頭。是就回傳名稱並停在冒號後面；不是就回到原位，回傳 None。"""
        start, name, flow = self.pos, None, None
        while True:
            found = PROPERTY.match(self.text, self.pos)
            if not found:
                break
            name, self.pos = found.group(1) or name, found.end()
        if self.at('"', "'", "*", "[", "{"):
            flow = self.flow_value(-1)
        elif self.plain_start(False):
            end = STOP[False].search(self.text, self.pos).start()
            flow, self.pos = self.text[self.pos:end].rstrip(" \t"), end
        colon = COLON.match(self.text, self.pos)
        if flow is None or not colon or "\n" in self.text[start:self.pos]:
            self.pos = start
            return None
        self.pos = colon.end()
        return self.keep(name, flow)

    def is_key(self):
        start = self.pos
        found, self.pos = self.key() is not None, start
        return found

    def build(self, pairs):
        """把 (名稱, 值, 位置) 組成對照。GitHub 目前不接受 <<，但意思很清楚，照規格合併。"""
        end, found, merged = self.pos, {}, {}
        for key, value, self.pos in pairs:
            if key == "<<":
                for item in value if isinstance(value, list) else [value]:
                    if not isinstance(item, dict):
                        self.fail()
                    merged = dict(item, **merged)
            elif not isinstance(key, str) or key in found:
                self.fail()
            else:
                found[key] = value
        self.pos = end
        return dict(merged, **found)

    def literal(self, parent):
        """| 與 > 後面的一整段文字；裡面長得像設定的行都只是文字。"""
        head = HEADER.match(self.text, self.pos)
        if not head or (head.group(2) and head.group(4)):
            self.fail()
        self.pos = head.end()
        keep, indent = head.group(2) or head.group(4), max(parent, 0) + int(head.group(3)) if head.group(3) else None
        lines = []
        while not self.done():
            line = REST.match(self.text, self.pos).group(0)
            spaces = len(line) - len(line.lstrip(" "))
            if spaces < len(line):
                if indent is None:
                    indent = max(spaces, parent + 1)
                if spaces < indent:
                    break
            lines.append(line if spaces < len(line) or indent is not None else "")
            self.pos = min(self.pos + len(line) + 1, len(self.text))
        lines = [line[indent or 0:] for line in lines]
        size = len(lines)
        while size and not lines[size - 1]:
            size -= 1
        body, rest = lines[:size], len(lines) - size + bool(size)
        text = "\n".join(body) if head.group(1) == "|" else self.join(body)
        if self.done() and not self.text.endswith("\n"):
            rest -= 1  # 檔案最後一行沒有換行
        return text + ("" if keep == "-" else "\n" * (rest if keep == "+" else min(rest, bool(body))))

    @staticmethod
    def join(lines):
        """> 的換行接成空格；縮排更深的行保留換行。"""
        text, gap, before = "", 0, None
        for line in lines:
            if not line:
                gap += 1
                continue
            deeper = line[0] in " \t"
            text += "\n" * (gap + (before is not None and (deeper or before))) or (" " if before is not None else "")
            text, gap, before = text + line, 0, deeper
        return text

    # ---------- 文字，以及用 [] {} 表示的寫法 ----------

    def flow_value(self, parent, flow=False):
        if self.at('"', "'"):
            return self.quoted()
        if self.at("["):
            return self.flow_list()
        if self.at("{"):
            return self.flow_map()
        if self.at("*"):
            return self.alias()
        return self.plain(parent, flow) if self.plain_start(flow) else self.fail()

    def quoted(self):
        single = self.at("'")
        found = (SINGLE if single else DOUBLE).match(self.text, self.pos)
        if not found:
            self.fail()

        def unescape(match):
            code = match.group(1)
            if code is None:
                return fold(match)
            if code[0] == "\n":
                return ""
            if len(code) > 1:
                return chr(int(code[1:], 16)) if int(code[1:], 16) < 0x110000 else self.fail()
            return ESCAPES[code] if code in ESCAPES else self.fail()

        text = re.sub(FOLD, fold, found.group(1)).replace("''", "'") if single else ESCAPE.sub(unescape, found.group(1))
        self.pos = found.end()
        return text

    def alias(self):
        found = ALIAS.match(self.text, self.pos)
        name = found.group(1) if found else ""
        if name.endswith(":") and name not in self.anchors:
            name = name[:-1]
        if name not in self.anchors:
            self.fail()
        self.pos += 1 + len(name)
        return self.anchors[name]

    def plain_start(self, flow):
        if self.done():
            return False
        char, after = self.text[self.pos], self.text[self.pos + 1:self.pos + 2]
        if char in "-?:":
            return bool(after) and after not in (" \t\n,[]{}" if flow else " \t\n")
        return char not in ",[]{}#&*!|>'\"%@` \t\n"

    def plain(self, parent, flow):
        text, gap = [], ""
        while True:
            end = STOP[flow].search(self.text, self.pos).start()
            piece = self.text[self.pos:end].rstrip(" \t")
            text += [gap, piece]
            self.pos += len(piece)
            if self.text[end:end + 1] != "\n":
                break
            stay, self.pos = self.pos, BLANK.match(self.text, end).end()
            if self.done() or self.at("#") or (not flow and self.column() <= parent) \
                    or (flow and (self.at(",", "[", "]", "{", "}") or STOP[True].match(self.text, self.pos))):
                self.pos = stay
                break
            gap = "\n" * (self.text.count("\n", end, self.pos) - 1) or " "
        return "".join(text)

    def flow_item(self):
        """讀 [] {} 裡的一項，回傳 (內容, 冒號後面的值, 位置, 有沒有冒號)。"""
        start, explicit = self.pos, self.sign("?")
        if explicit:
            self.pos += 1
        value, quoted = self.flow_node()
        self.skip()
        # 引號或括號後面的冒號可以緊接著值，例如 {"a":1}。
        if not self.at(":") or not (quoted or self.text[self.pos + 1:self.pos + 2] in ("", *" \t\n,[]{}")):
            return value, "", start, explicit
        self.pos += 1
        return value, self.flow_node(empty=True)[0], start, True

    def flow_node(self, empty=False):
        name, tagged = None, False
        while True:
            self.skip()
            found = PROPERTY.match(self.text, self.pos)
            if not found:
                break
            name, self.pos, tagged = found.group(1) or name, found.end(), True
        if self.at(",", "]", "}") and (empty or tagged):
            return self.keep(name, ""), False
        quoted = self.at('"', "'", "[", "{")
        return self.keep(name, self.flow_value(-1, flow=True)), quoted

    def flow_entries(self, close):
        self.pos += 1
        entries = []
        while True:
            self.skip()
            if self.at(close):
                self.pos += 1
                return entries
            entries.append(self.flow_item())
            self.skip()
            if self.at(","):
                self.pos += 1
            elif not self.at(close):
                self.fail()

    def flow_list(self):
        return [self.build([item[:3]]) if item[3] else item[0] for item in self.flow_entries("]")]

    def flow_map(self):
        return self.build([item[:3] for item in self.flow_entries("}")])


def read_yaml(text):
    """讀一份 YAML，讀不懂就丟出 YamlError。"""
    reader = Reader(text)
    try:
        return reader.document()
    except RecursionError:
        raise YamlError(reader.text.count("\n", 0, reader.pos) + 1) from None
