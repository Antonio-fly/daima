# -*- coding: utf-8 -*-
"""牛马便签 — Windows desktop organizer (PySide6 + SQLite)."""
import os
import sys
import sqlite3
import json
import re
import time
import uuid
import calendar
import shutil
import ctypes
from pathlib import Path
from datetime import datetime
from html import escape

from PySide6.QtCore import Qt, QDate, QDateTime, QTimer, QSize, QEvent, QObject, QAbstractNativeEventFilter, QSignalBlocker, Signal
from PySide6.QtGui import (QIcon, QColor, QFont, QTextCharFormat, QTextCursor, QTextListFormat, QPainter,
                           QAction, QKeySequence, QTextImageFormat, QGuiApplication)
from PySide6.QtWidgets import (QApplication, QMainWindow, QWidget, QFrame, QHBoxLayout, QVBoxLayout,
    QGridLayout, QPushButton, QLabel, QLineEdit, QTextEdit, QListWidget, QListWidgetItem,
    QCalendarWidget, QSplitter, QComboBox, QMenu, QMessageBox, QColorDialog, QInputDialog,
    QFileDialog, QSystemTrayIcon, QStyle, QToolBar, QDialog, QDialogButtonBox, QFormLayout,
    QSpinBox, QSlider, QCheckBox, QScrollArea, QDateTimeEdit, QStackedWidget, QFontComboBox,
    QTextBrowser, QGraphicsOpacityEffect, QDateEdit)

from calendar_page import CalendarPage
from desktop_tools import DesktopTools, TodayBoard
from calendar_store import lunar_labels, official_day

APP_NAME = '牛马便签'
APP_VERSION = '1.0.1'
CATEGORIES = [('工作','#33a2e6'),('生活','#43ad5c'),('学习','#9d65dd'),('待办','#f9ac23'),('灵感','#ef7094'),('个人成长','#f1c841')]
NOTE_COLORS = ['#d7eafe','#ffebaa','#ffd3df','#dcf4db','#f0dcff','#fff9db','#f5f8ed']


def asset(filename):
    base = Path(getattr(sys, '_MEIPASS', Path(__file__).resolve().parent))
    packaged = base / 'assets' / filename
    return str(packaged if packaged.exists() else base / filename)


def data_dir():
    root = Path(os.environ.get('APPDATA', str(Path.home()))) / 'NiuMaNotes'
    old_root = root.parent / 'QingNingNotes'
    if not root.exists() and old_root.exists():
        shutil.copytree(old_root, root)
    root.mkdir(parents=True, exist_ok=True)
    (root / 'images').mkdir(exist_ok=True)
    (root / 'attachments').mkdir(exist_ok=True)
    return root


DB = data_dir() / 'notes.db'


class Store:
    def __init__(self):
        self.conn = sqlite3.connect(DB)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute('PRAGMA journal_mode=WAL')
        self.conn.executescript('''
        CREATE TABLE IF NOT EXISTS notes (
          id TEXT PRIMARY KEY, title TEXT NOT NULL DEFAULT '', html TEXT NOT NULL DEFAULT '',
          content TEXT NOT NULL DEFAULT '', category TEXT NOT NULL DEFAULT '工作',
          tags TEXT NOT NULL DEFAULT '', color TEXT NOT NULL DEFAULT '#d7eafe', opacity INTEGER NOT NULL DEFAULT 94,
          pinned INTEGER NOT NULL DEFAULT 0, archived INTEGER NOT NULL DEFAULT 0,
          trashed INTEGER NOT NULL DEFAULT 0, reminder TEXT NOT NULL DEFAULT '',
          reminded INTEGER NOT NULL DEFAULT 0, x INTEGER, y INTEGER, w INTEGER DEFAULT 335, h INTEGER DEFAULT 300,
          created TEXT NOT NULL, updated TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS files (
          id TEXT PRIMARY KEY, note_id TEXT NOT NULL, name TEXT NOT NULL, path TEXT NOT NULL,
          FOREIGN KEY(note_id) REFERENCES notes(id));
        CREATE INDEX IF NOT EXISTS idx_notes_updated ON notes(updated);
        ''')
        # Preserve existing databases. Existing notes keep their original creation day,
        # never the last-edit day, as their initial calendar association.
        columns={row[1] for row in self.conn.execute('PRAGMA table_info(notes)')}
        if 'note_date' not in columns:
            self.conn.execute("ALTER TABLE notes ADD COLUMN note_date TEXT NOT NULL DEFAULT ''")
            self.conn.execute("UPDATE notes SET note_date=substr(created,1,10) WHERE note_date=''")
            self.conn.commit()
        self.conn.execute("UPDATE notes SET note_date=substr(created,1,10) WHERE note_date=''")
        if 'board_lane' not in columns:
            self.conn.execute("ALTER TABLE notes ADD COLUMN board_lane TEXT NOT NULL DEFAULT 'doing'")
        self.conn.commit()

    def add(self, title='新便签', category='工作', color=None, note_date=None, board_lane='doing'):
        nid = uuid.uuid4().hex
        now = datetime.now().isoformat(timespec='seconds')
        chosen=note_date or now[:10]
        self.conn.execute('INSERT INTO notes(id,title,category,color,note_date,created,updated,board_lane) VALUES(?,?,?,?,?,?,?,?)',
                          (nid,title,category,color or NOTE_COLORS[len(self.all()) % len(NOTE_COLORS)],chosen,now,now,board_lane))
        self.conn.commit()
        return nid

    def add_batch(self, title, html, content, days):
        now = datetime.now().isoformat(timespec='seconds')
        with self.conn:
            self.conn.executemany(
                'INSERT INTO notes(id,title,html,content,note_date,created,updated) VALUES(?,?,?,?,?,?,?)',
                [(uuid.uuid4().hex, title, html, content, day.isoformat(), now, now) for day in days])

    def get(self, nid):
        r = self.conn.execute('SELECT * FROM notes WHERE id=?',(nid,)).fetchone()
        return dict(r) if r else None

    def all(self, mode='active', category=None, query=''):
        sql = 'SELECT * FROM notes WHERE 1=1'
        vals = []
        sql += {'active':' AND trashed=0 AND archived=0','archive':' AND archived=1 AND trashed=0',
                'trash':' AND trashed=1','all':' AND trashed=0'}.get(mode,'')
        if category and category != '全部':
            sql += ' AND category=?'; vals.append(category)
        if query.strip():
            sql += ' AND (title LIKE ? OR content LIKE ? OR tags LIKE ?)'
            vals.extend(['%'+query+'%']*3)
        sql += ' ORDER BY pinned DESC, updated DESC'
        return [dict(r) for r in self.conn.execute(sql,vals)]

    def update(self, nid, **fields):
        valid = {'title','html','content','category','tags','color','opacity','pinned','archived','trashed','note_date',
                 'reminder','reminded','x','y','w','h','board_lane'}
        fields = {k:v for k,v in fields.items() if k in valid}
        if not fields: return
        fields['updated'] = datetime.now().isoformat(timespec='seconds')
        self.conn.execute('UPDATE notes SET '+','.join(k+'=?' for k in fields)+' WHERE id=?',
                          [*fields.values(),nid]); self.conn.commit()

    def destroy(self,nid):
        self.conn.execute('DELETE FROM files WHERE note_id=?',(nid,))
        self.conn.execute('DELETE FROM notes WHERE id=?',(nid,)); self.conn.commit()

    def file_add(self,nid,path):
        dest = data_dir()/'attachments'/(uuid.uuid4().hex+'_'+Path(path).name)
        shutil.copy2(path,dest)
        self.conn.execute('INSERT INTO files VALUES(?,?,?,?)',(uuid.uuid4().hex,nid,Path(path).name,str(dest)))
        self.conn.commit()

    def files(self,nid):
        return [dict(x) for x in self.conn.execute('SELECT * FROM files WHERE note_id=?',(nid,))]


class HotkeyFilter(QAbstractNativeEventFilter):
    """RegisterHotKey -> WM_HOTKEY; Windows prevents duplicate key delivery."""
    triggered = None
    def nativeEventFilter(self, eventType, message):
        if sys.platform != 'win32' or eventType not in (b'windows_generic_MSG', b'windows_dispatcher_MSG'): return False, 0
        from ctypes import wintypes
        class MSG(ctypes.Structure):
            _fields_ = [('hwnd',wintypes.HWND),('message',wintypes.UINT),('wParam',wintypes.WPARAM),
                        ('lParam',wintypes.LPARAM),('time',wintypes.DWORD),('pt',wintypes.POINT)]
        m = MSG.from_address(int(message))
        if m.message == 0x0312 and m.wParam == 0xB121:
            if self.triggered: self.triggered(int(m.wParam))
            return True,0
        return False,0


class F12Listener(QObject):
    double_pressed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.handle = None
        self.is_down = False
        self.last_press = None

    def observe(self, pressed, now):
        if pressed and not self.is_down:
            if self.last_press is not None and now - self.last_press <= 0.7:
                self.last_press = None
                self.double_pressed.emit()
            else:
                self.last_press = now
        self.is_down = pressed

    def start(self):
        from ctypes import wintypes

        class KeyboardEvent(ctypes.Structure):
            _fields_ = [('vk', wintypes.DWORD), ('scan', wintypes.DWORD),
                        ('flags', wintypes.DWORD), ('time', wintypes.DWORD),
                        ('extra', ctypes.c_size_t)]

        # Hook pointers and LRESULT must be pointer-sized on 64-bit Windows.
        callback_type = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int,
                                           wintypes.WPARAM, wintypes.LPARAM)
        user32 = ctypes.windll.user32
        call_next = user32.CallNextHookEx
        call_next.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
        call_next.restype = ctypes.c_ssize_t

        @callback_type
        def keyboard_event(code, message, address):
            if code == 0:
                event = KeyboardEvent.from_address(address)
                if event.vk == 0x7B and not event.flags & 0x10:  # VK_F12, physical input
                    self.observe(not bool(event.flags & 0x80), time.monotonic())
            return call_next(None, code, message, address)

        # Keep the callback alive until the hook is removed.
        self.callback = keyboard_event
        get_module = ctypes.windll.kernel32.GetModuleHandleW
        get_module.argtypes = (wintypes.LPCWSTR,)
        get_module.restype = wintypes.HMODULE
        install = user32.SetWindowsHookExW
        install.argtypes = (ctypes.c_int, callback_type, wintypes.HMODULE, wintypes.DWORD)
        install.restype = wintypes.HANDLE
        self.handle = install(13, self.callback, get_module(None), 0)  # WH_KEYBOARD_LL
        return bool(self.handle)

    def stop(self):
        if self.handle:
            from ctypes import wintypes

            remove = ctypes.windll.user32.UnhookWindowsHookEx
            remove.argtypes = (wintypes.HANDLE,)
            remove.restype = wintypes.BOOL
            if remove(self.handle):
                self.handle = None


class Sticky(QWidget):
    """Independently movable, resizable floating sticky note."""
    def __init__(self, owner, nid):
        super().__init__(None, Qt.WindowType.Tool)
        self.owner, self.nid = owner,nid
        n = owner.store.get(nid)
        if not n: return
        self.setWindowTitle(n['title'])
        self.setMinimumSize(240,180)
        self.resize(n['w'] or 335,n['h'] or 300)
        if n['x'] is not None and n['y'] is not None: self.move(n['x'],n['y'])
        self.setWindowIcon(owner.icon)
        self.setWindowOpacity(max(.35,n['opacity']/100))
        self.dragpos = None
        self.edge = False
        self.normal_geometry = None
        lay = QVBoxLayout(self); lay.setContentsMargins(10,10,10,10)
        self.panel = QFrame(); self.panel.setObjectName('stickyPanel'); lay.addWidget(self.panel)
        inner = QVBoxLayout(self.panel); inner.setContentsMargins(10,8,10,8)
        hdr = QHBoxLayout(); inner.addLayout(hdr)
        self.title = QLineEdit(n['title']); self.title.setFrame(False); self.title.setStyleSheet('font-weight:700;font-size:15px;background:transparent;')
        hdr.addWidget(self.title)
        for symbol,slot,tip in [('📌',self.toggle_top,'置顶'),('▢',self.open_main,'在主窗口编辑'),('×',self.hide,'隐藏便签')]:
            b=QPushButton(symbol); b.setFixedSize(27,27); b.setToolTip(tip);b.clicked.connect(slot);hdr.addWidget(b)
        self.text = QTextEdit(); self.text.setAcceptRichText(True); self.text.setHtml(n['html'] or '')
        self.text.setStyleSheet('background:transparent;border:0;font-size:14px;');inner.addWidget(self.text)
        self.tip = QLabel('拖动标题栏移动 · 拖动窗口边框调整大小'); self.tip.setStyleSheet('color:#5c6e64;font-size:10px;');inner.addWidget(self.tip)
        self.title.editingFinished.connect(self.save)
        self.text.textChanged.connect(self.debounce)
        self.timer=QTimer(self);self.timer.setSingleShot(True);self.timer.timeout.connect(self.save)
        self.refresh_color()

    def debounce(self): self.timer.start(700)
    def refresh_color(self):
        n=self.owner.store.get(self.nid)
        if n:self.panel.setStyleSheet(f'#stickyPanel{{background:{n["color"]};border-radius:13px;}}')
    def save(self):
        if self.owner.store.get(self.nid):
            self.owner.store.update(self.nid,title=self.title.text(),html=self.text.toHtml(),content=self.text.toPlainText(),
                                    x=self.x(),y=self.y(),w=self.width(),h=self.height())
            self.owner.reload_list(keep=True)
            self.owner.refresh_calendar()
    def toggle_top(self):
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint,not bool(self.windowFlags() & Qt.WindowType.WindowStaysOnTopHint))
        self.show()
    def open_main(self):
        self.owner.show_normal();self.owner.select_id(self.nid)
    def moveEvent(self,e):
        if hasattr(self,'timer'):self.timer.start(800)
        super().moveEvent(e)
    def resizeEvent(self,e):
        if hasattr(self,'timer'):self.timer.start(800)
        super().resizeEvent(e)
    def enterEvent(self,e):
        if self.edge and self.normal_geometry:
            self.setGeometry(self.normal_geometry);self.edge=False
        super().enterEvent(e)
    def leaveEvent(self,e):
        # Auto-hide when touching a side of the current screen.
        if not self.isVisible() or self.edge: return
        g = self.screen().availableGeometry() if self.screen() else None
        if not g:return
        r=self.geometry();nx=None
        if r.x()<=g.x()+6:nx=g.x()-r.width()+18
        elif r.right()>=g.right()-6:nx=g.right()-18
        if nx is not None:
            self.normal_geometry=r
            self.edge=True
            self.move(nx,r.y())
        super().leaveEvent(e)
    def closeEvent(self,e):
        self.save();self.owner.stickies.pop(self.nid,None);super().closeEvent(e)


class NoteTextEdit(QTextEdit):
    """Paste screenshots into persistent image files and toggle ☐/☑ on double click."""
    def __init__(self, parent=None):
        super().__init__(parent)

    def insertFromMimeData(self, source):
        if source.hasImage():
            im = source.imageData()
            if not im.isNull():
                path = data_dir()/'images'/(uuid.uuid4().hex+'.png')
                im.save(str(path), 'PNG')
                self.insertHtml('<img src="%s" width="340" />' % escape(path.as_uri(), quote=True))
                return
        super().insertFromMimeData(source)

    def mouseDoubleClickEvent(self, event):
        cursor = self.cursorForPosition(event.position().toPoint())
        block = cursor.block()
        txt = block.text()
        if txt.startswith('☐ ') or txt.startswith('☑ '):
            completed = txt.startswith('☐ ')
            cursor.setPosition(block.position())
            cursor.movePosition(QTextCursor.MoveOperation.Right, QTextCursor.MoveMode.KeepAnchor)
            cursor.insertText('☑' if completed else '☐')
            cursor.select(QTextCursor.SelectionType.BlockUnderCursor)
            fmt = QTextCharFormat();fmt.setFontStrikeOut(completed)
            cursor.mergeCharFormat(fmt)
            return
        super().mouseDoubleClickEvent(event)


class Editor(QWidget):
    def __init__(self,owner):
        super().__init__();self.owner=owner;self.nid=None;self.loading=False
        root=QVBoxLayout(self);root.setContentsMargins(14,10,14,12);root.setSpacing(8)
        h=QHBoxLayout();root.addLayout(h)
        self.title=QLineEdit();self.title.setPlaceholderText('便签标题');self.title.setObjectName('noteTitle');h.addWidget(self.title)
        self.pin=QPushButton('☆ 收藏');self.pin.clicked.connect(self.toggle_pin);h.addWidget(self.pin)
        self.float_btn=QPushButton('↗ 桌面便签');self.float_btn.clicked.connect(self.float_note);h.addWidget(self.float_btn)
        self.archive=QPushButton('归档');self.archive.clicked.connect(owner.archive_current);h.addWidget(self.archive)
        self.restore=QPushButton('恢复');self.restore.clicked.connect(owner.restore_current);h.addWidget(self.restore)
        self.delete=QPushButton('删除');self.delete.clicked.connect(self.trash);h.addWidget(self.delete)
        meta=QHBoxLayout();root.addLayout(meta)
        self.category=QComboBox();self.category.addItems([x[0] for x in CATEGORIES]);meta.addWidget(QLabel('分类'));meta.addWidget(self.category)
        self.tags=QLineEdit();self.tags.setPlaceholderText('标签：多个用逗号分隔');meta.addWidget(self.tags,2)
        meta.addWidget(QLabel('事项日期'))
        self.note_date=QDateEdit(QDate.currentDate());self.note_date.setCalendarPopup(True)
        self.note_date.setDisplayFormat('yyyy-MM-dd');self.note_date.setToolTip('便签所属日期，修改后将在日历中同步移动')
        meta.addWidget(self.note_date)
        colorbtn=QPushButton('🎨 背景');colorbtn.clicked.connect(self.pick_color);meta.addWidget(colorbtn)
        meta.addWidget(QLabel('透明度'))
        self.opacity=QSlider(Qt.Orientation.Horizontal);self.opacity.setRange(35,100);self.opacity.setFixedWidth(78);meta.addWidget(self.opacity)
        bar=QHBoxLayout();root.addLayout(bar)
        def tool(label,fn,tip=''):
            b=QPushButton(label);b.setToolTip(tip);b.setFixedHeight(30);bar.addWidget(b);b.clicked.connect(fn);return b
        tool('B',lambda:self.format_toggle('bold'),'粗体');tool('I',lambda:self.format_toggle('italic'),'斜体')
        tool('U',lambda:self.format_toggle('underline'),'下划线')
        self.fontsize=QComboBox();self.fontsize.addItems(['10','12','14','16','18','20','24','28','32']);self.fontsize.setCurrentText('14');self.fontsize.currentTextChanged.connect(self.set_font_size);bar.addWidget(self.fontsize)
        tool('字色',self.text_color);tool('• 列表',lambda:self.make_list(QTextListFormat.Style.ListDisc))
        tool('1. 列表',lambda:self.make_list(QTextListFormat.Style.ListDecimal))
        tool('⇥',self.indent);tool('☑ 待办',self.insert_checkbox)
        tool('图片',self.insert_image);tool('附件',self.attach_file)
        self.body=NoteTextEdit();self.body.setAcceptRichText(True);self.body.setPlaceholderText('在这里记录灵感、任务与日常…\n可以 Ctrl+V 粘贴截图');self.body.setMinimumHeight(200)
        root.addWidget(self.body,1)
        reminder=QHBoxLayout();root.addLayout(reminder)
        self.reminder_on=QCheckBox('提醒');reminder.addWidget(self.reminder_on)
        self.reminder_at=QDateTimeEdit(QDateTime.currentDateTime());self.reminder_at.setCalendarPopup(True);self.reminder_at.setDisplayFormat('yyyy-MM-dd HH:mm');reminder.addWidget(self.reminder_at)
        self.files_btn=QPushButton('查看附件');self.files_btn.clicked.connect(self.show_files);reminder.addWidget(self.files_btn)
        reminder.addStretch(1)
        self.status=QLabel('自动保存已开启');root.addWidget(self.status)
        self.save_timer=QTimer(self);self.save_timer.setSingleShot(True);self.save_timer.timeout.connect(self.save)
        for w in [self.title,self.tags]:w.textChanged.connect(self.schedule)
        self.body.textChanged.connect(self.schedule)
        self.category.currentTextChanged.connect(self.schedule)
        self.opacity.valueChanged.connect(self.schedule)
        self.reminder_on.toggled.connect(self.schedule)
        self.reminder_at.dateTimeChanged.connect(self.schedule)
        self.note_date.dateChanged.connect(self.schedule)
        self.setEnabled(False)

    def schedule(self,*_):
        if not self.loading and self.nid:self.save_timer.start(450)
    def load_note(self,nid):
        if self.nid and self.nid!=nid:self.save()
        n=self.owner.store.get(nid)
        self.nid=nid if n else None
        self.setEnabled(bool(n))
        if not n:return
        self.loading=True
        self.archive.setVisible(not bool(n['archived'] or n['trashed']))
        self.restore.setVisible(bool(n['archived'] or n['trashed']))
        self.delete.setText('永久删除' if n['trashed'] else '删除')
        self.title.setText(n['title']);self.category.setCurrentText(n['category']);self.tags.setText(n['tags'])
        parsed_date=QDate.fromString(n['note_date'],'yyyy-MM-dd')
        self.note_date.setDate(parsed_date if parsed_date.isValid() else QDate.currentDate())
        self.body.setHtml(n['html'] or '');self.opacity.setValue(n['opacity']);self.pin.setText('★ 已收藏' if n['pinned'] else '☆ 收藏')
        self.reminder_on.setChecked(bool(n['reminder']))
        if n['reminder']:
            dt=QDateTime.fromString(n['reminder'],'yyyy-MM-dd HH:mm')
            if dt.isValid():self.reminder_at.setDateTime(dt)
        self.apply_color(n['color']);self.loading=False
        self.status.setText('自动保存已开启')

    def apply_color(self,color):self.body.setStyleSheet('QTextEdit{background:%s;border-radius:12px;padding:12px;color:#25352c;}'%color)
    def save(self):
        if self.loading or not self.nid or not self.owner.store.get(self.nid):return
        self.save_timer.stop()
        reminder=self.reminder_at.dateTime().toString('yyyy-MM-dd HH:mm') if self.reminder_on.isChecked() else ''
        current=self.owner.store.get(self.nid)
        self.owner.store.update(self.nid,title=self.title.text() or '无标题',html=self.body.toHtml(),
            content=self.body.toPlainText(),category=self.category.currentText(),tags=self.tags.text(),
            opacity=self.opacity.value(),note_date=self.note_date.date().toString('yyyy-MM-dd'),
            reminder=reminder,reminded=0 if reminder!=current['reminder'] else current['reminded'])
        self.status.setText('✓ 已保存 · '+datetime.now().strftime('%H:%M:%S'))
        self.owner.reload_list(keep=True);self.owner.refresh_calendar()
    def format_toggle(self,key):
        f=QTextCharFormat();cur=self.body.currentCharFormat()
        if key=='bold':f.setFontWeight(QFont.Weight.Normal if cur.fontWeight()==QFont.Weight.Bold else QFont.Weight.Bold)
        elif key=='italic':f.setFontItalic(not cur.fontItalic())
        else:f.setFontUnderline(not cur.fontUnderline())
        self.body.mergeCurrentCharFormat(f);self.body.setFocus()
    def set_font_size(self,s):
        if self.loading:return
        f=QTextCharFormat();f.setFontPointSize(float(s));self.body.mergeCurrentCharFormat(f)
    def text_color(self):
        c=QColorDialog.getColor(parent=self)
        if c.isValid():
            f=QTextCharFormat();f.setForeground(c);self.body.mergeCurrentCharFormat(f)
    def make_list(self,style):
        cur=self.body.textCursor();fmt=QTextListFormat();fmt.setStyle(style);cur.createList(fmt)
    def indent(self):
        cur=self.body.textCursor();fmt=cur.blockFormat();fmt.setIndent(fmt.indent()+1);cur.setBlockFormat(fmt)
    def insert_checkbox(self):
        # Native rich-text checkbox glyph; users can toggle it through the editor toolbar.
        self.body.insertHtml('<p>☐ 待办事项</p>')
    def insert_image(self):
        path,_=QFileDialog.getOpenFileName(self,'插入图片','','图片 (*.png *.jpg *.jpeg *.gif *.bmp)')
        if path:self.add_image(path)
    def add_image(self,path):
        dest=data_dir()/'images'/(uuid.uuid4().hex+Path(path).suffix.lower())
        shutil.copy2(path,dest)
        self.body.insertHtml('<img src="%s" width="340" />'%escape(dest.as_uri(),quote=True))
        self.schedule()
    def attach_file(self):
        if not self.nid:return
        path,_=QFileDialog.getOpenFileName(self,'添加附件')
        if path:self.owner.store.file_add(self.nid,path);self.status.setText('✓ 已添加附件 '+Path(path).name)
    def show_files(self):
        if not self.nid:return
        f=self.owner.store.files(self.nid)
        if not f:QMessageBox.information(self,'附件','当前便签暂无附件。');return
        labels=[x['name'] for x in f]
        v,ok=QInputDialog.getItem(self,'打开附件','选择附件',labels,0,False)
        if ok:
            from PySide6.QtGui import QDesktopServices
            from PySide6.QtCore import QUrl
            QDesktopServices.openUrl(QUrl.fromLocalFile(f[labels.index(v)]['path']))
    def pick_color(self):
        if not self.nid:return
        n=self.owner.store.get(self.nid)
        c=QColorDialog.getColor(QColor(n['color']),self,'选择便签背景色')
        if c.isValid():self.owner.store.update(self.nid,color=c.name());self.apply_color(c.name());self.owner.update_sticky(self.nid)
    def toggle_pin(self):
        if self.nid:
            n=self.owner.store.get(self.nid);self.owner.store.update(self.nid,pinned=0 if n['pinned'] else 1)
            self.pin.setText('★ 已收藏' if not n['pinned'] else '☆ 收藏');self.owner.reload_list(keep=True)
    def float_note(self):
        if self.nid:self.save();self.owner.open_sticky(self.nid)
    def trash(self):
        if self.nid:self.owner.move_to_trash(self.nid)


class NoteCalendar(QCalendarWidget):
    """Calendar with persistent visual markers based on note_date, not updated."""
    def __init__(self,parent=None):
        super().__init__(parent)
        self.note_counts={}
        self.batch_range = None
        self.show_official = True
        self.event_days = set()

    def set_note_counts(self, counts):
        for key in self.note_counts.keys() | counts.keys():
            if bool(self.note_counts.get(key)) == bool(counts.get(key)):
                continue
            fmt = QTextCharFormat()
            if key in counts:
                fmt.setBackground(QColor('#d5edcd'))
                fmt.setForeground(QColor('#20472c'))
                fmt.setFontWeight(QFont.Weight.Bold)
            self.setDateTextFormat(QDate.fromString(key, 'yyyy-MM-dd'), fmt)
        self.note_counts = counts
        self.updateCells()

    def paintCell(self, painter, rect, day):
        super().paintCell(painter, rect, day)
        key = day.toString('yyyy-MM-dd')
        count = self.note_counts.get(key, 0)
        local_day = day.toPython()
        lunar, term, festival = lunar_labels(local_day)
        holiday = official_day(local_day) if self.show_official else ''
        selected = day == self.selectedDate()
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        font = painter.font()
        font.setBold(bool(count or holiday))
        font.setPointSize(8)
        painter.setFont(font)
        suffix = holiday or term or festival or lunar
        if key in self.event_days:
            suffix = '• ' + suffix
        available = rect.adjusted(4, rect.height() - 16, -4, -2)
        suffix = painter.fontMetrics().elidedText(suffix, Qt.TextElideMode.ElideRight, available.width())
        if rect.height() >= 35:
            painter.setPen(QColor('#ffffff' if selected else '#a04431' if holiday else '#425c52'))
            painter.drawText(available, Qt.AlignmentFlag.AlignCenter, suffix)
        if self.batch_range and self.batch_range[0] <= local_day <= self.batch_range[1]:
            painter.setPen(QColor('#235bb5'))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(rect.adjusted(1, 1, -2, -2), 4, 4)
        if count:
            badge = rect.adjusted(rect.width() - 29, 3, -3, -rect.height() + 19)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor('#27683a'))
            painter.drawRoundedRect(badge, 7, 7)
            painter.setPen(QColor('#ffffff'))
            painter.drawText(badge, Qt.AlignmentFlag.AlignCenter, str(count) if count < 100 else '99+')
        painter.restore()


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.store=Store();self.icon=QIcon(asset('icon.ico'))
        self.setWindowIcon(self.icon);self.setWindowTitle(f'{APP_NAME} v{APP_VERSION} · 日历与桌面笔记')
        self.resize(1290,785);self.setMinimumSize(1020,610)
        self.stickies={};self.hidden_stickies=[];self.mode='active';self.selected_category='全部';self.quit_real=False
        root=QWidget();root.setObjectName('root');self.setCentralWidget(root)
        main=QHBoxLayout(root);main.setContentsMargins(12,12,12,12);main.setSpacing(10)
        sidebar=QFrame();sidebar.setObjectName('sidebar');sidebar.setFixedWidth(225)
        main.addWidget(sidebar)
        sl=QVBoxLayout(sidebar);sl.setContentsMargins(14,17,14,14);sl.setSpacing(9)
        logo=QLabel('🐮  牛马便签');logo.setObjectName('logo');sl.addWidget(logo)
        motto=QLabel('让每一件小事都闪闪发光');motto.setStyleSheet('color:#547557');sl.addWidget(motto)
        self.search=QLineEdit();self.search.setPlaceholderText('🔎 搜索便签 / 标签 / 内容');self.search.textChanged.connect(self.reload_list);sl.addWidget(self.search)
        self.cat_buttons={}
        for label,callback in [('▥  今日便签墙',self.show_board),('▦  日历视图',self.show_calendar),('▤  全部笔记',lambda:self.change_mode('active')),
            ('☆  星标收藏',self.favorites),('◷  最近使用',lambda:self.change_mode('active')),
            ('▣  归档',lambda:self.change_mode('archive')),('▤  回收站',lambda:self.change_mode('trash'))]:
            b=QPushButton(label);b.setObjectName('nav');b.clicked.connect(callback);sl.addWidget(b)
        sl.addSpacing(9);sl.addWidget(QLabel('我的分类'))
        for name,color in CATEGORIES:
            b=QPushButton('●  '+name);b.setObjectName('nav');b.setStyleSheet('text-align:left;color:'+color+';font-weight:700;')
            b.clicked.connect(lambda _,n=name:self.filter_category(n));sl.addWidget(b)
        sl.addStretch(1)
        new=QPushButton('＋  新建便签');new.setObjectName('primary');new.clicked.connect(self.new_note);sl.addWidget(new)
        settings=QPushButton('⚙  隐藏到系统托盘');settings.setObjectName('nav');settings.clicked.connect(self.hide_all);sl.addWidget(settings)
        workspace = QVBoxLayout()
        main.addLayout(workspace, 1)
        desktop_bar = QHBoxLayout()
        workspace.addLayout(desktop_bar)
        desktop_bar.addStretch()
        self.stack = QStackedWidget()
        workspace.addWidget(self.stack, 1)
        notespage=QWidget();self.stack.addWidget(notespage)
        nl=QVBoxLayout(notespage);nl.setContentsMargins(0,0,0,0)
        heading=QHBoxLayout();nl.addLayout(heading)
        self.heading=QLabel('全部笔记');self.heading.setObjectName('heading');heading.addWidget(self.heading);heading.addStretch()
        add=QPushButton('＋ 新建便签');add.setObjectName('primary');add.clicked.connect(self.new_note);heading.addWidget(add)
        splitter=QSplitter(Qt.Orientation.Horizontal);nl.addWidget(splitter,1)
        left=QFrame();left.setObjectName('noteListPanel');ll=QVBoxLayout(left);ll.setContentsMargins(10,10,10,10)
        self.list=QListWidget();self.list.setSpacing(5);self.list.currentItemChanged.connect(self.on_select);ll.addWidget(self.list)
        splitter.addWidget(left)
        self.editor=Editor(self);splitter.addWidget(self.editor)
        splitter.setSizes([250,720]);splitter.setStretchFactor(1,1)
        self.calendar=NoteCalendar();self.calendar.setGridVisible(True);self.calendar.setNavigationBarVisible(True)
        self.calendar.setMinimumHeight(325)
        self.calendar.setVerticalHeaderFormat(QCalendarWidget.VerticalHeaderFormat.NoVerticalHeader)
        self.calendar.currentPageChanged.connect(self.calendar_page_changed)
        self.calendar.activated.connect(self.new_note_on_date)
        self.calendar_page = CalendarPage(self, self.calendar)
        self.stack.addWidget(self.calendar_page)
        self.calendar.selectionChanged.connect(lambda: self.show_date_notes(self.calendar.selectedDate()))
        cl = self.calendar_page.notes_layout
        daybar=QHBoxLayout();cl.addLayout(daybar)
        self.day_heading=QLabel('当日便签事项');daybar.addWidget(self.day_heading);daybar.addStretch()
        self.add_day=QPushButton('＋ 在所选日期新建便签');self.add_day.setObjectName('primary')
        self.add_day.clicked.connect(self.new_calendar_note);daybar.addWidget(self.add_day)
        self.calendar.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.calendar.customContextMenuRequested.connect(self.calendar_context_menu)
        self.day_notes=QListWidget();self.day_notes.itemDoubleClicked.connect(self.calendar_open_note);cl.addWidget(self.day_notes,1)
        self.board = TodayBoard(self)
        self.stack.addWidget(self.board)
        self.desktop = DesktopTools(self)
        deadline_button = QPushButton('截止日倒计时贴纸')
        deadline_button.clicked.connect(self.desktop.manage)
        desktop_bar.addWidget(deadline_button)
        companion = QPushButton()
        companion.setCheckable(True)
        companion.toggled.connect(lambda checked: self.desktop.companion_action.setChecked(checked))

        def sync_companion_button():
            enabled = self.desktop.companion_action.isChecked()
            with QSignalBlocker(companion):
                companion.setChecked(enabled)
            companion.setText('牛马搭档：' + ('已开启' if enabled else '已关闭'))

        self.desktop.companion_action.toggled.connect(sync_companion_button)
        sync_companion_button()
        desktop_bar.addWidget(companion)
        self.tray=QSystemTrayIcon(self.icon,self)
        menu=QMenu();a=menu.addAction('显示主窗口');a.triggered.connect(self.show_normal)
        b=menu.addAction('新建便签');b.triggered.connect(lambda: self.new_note(use_calendar=False))
        menu.addSeparator();a=menu.addAction('退出程序');a.triggered.connect(self.real_quit)
        reminders = QAction('日程提醒中心', self)
        menu.insertAction(menu.actions()[-1], reminders)
        reminders.triggered.connect(self.calendar_page.notifications)
        menu.insertAction(a, self.desktop.companion_action)
        deadline_action = QAction('截止日贴纸', self)
        deadline_action.triggered.connect(lambda: (self.show_normal(), self.desktop.manage()))
        menu.insertAction(a, deadline_action)
        board_action = QAction('今日便签墙', self)
        board_action.triggered.connect(lambda: (self.show_normal(), self.show_board()))
        menu.insertAction(a, board_action)
        self.tray.setContextMenu(menu);self.tray.activated.connect(self.tray_activated);self.tray.show()
        self.notice=QTimer(self);self.notice.timeout.connect(self.check_reminders);self.notice.start(20000)
        self.hotkey = HotkeyFilter()
        self.hotkey.triggered = self.toggle_from_alternate_hotkey
        self.f12 = F12Listener(self)
        self.f12.double_pressed.connect(self.toggle_show, Qt.ConnectionType.QueuedConnection)
        self.alternate_hotkey = False
        shortcuts = []
        if sys.platform == 'win32':
            app = QApplication.instance()
            app.installNativeEventFilter(self.hotkey)
            app.aboutToQuit.connect(self.release_hotkeys)
            user32 = ctypes.windll.user32
            # MOD_NOREPEAT | MOD_CONTROL | MOD_ALT, VK_N
            self.alternate_hotkey = bool(user32.RegisterHotKey(None, 0xB121, 0x4003, 0x4E))
            if self.alternate_hotkey:
                shortcuts.append('Ctrl+Alt+N')
            if self.f12.start():
                shortcuts.append('连续按两次 F12')
            if len(shortcuts) < 2:
                QTimer.singleShot(2500, lambda: self.tray.showMessage(
                    APP_NAME, '部分全局快捷键不可用。' + self.wake_hint))
        shortcuts.append('双击托盘图标')
        self.wake_hint = '可用 ' + '、'.join(shortcuts) + ' 唤醒或隐藏。'
        self.tray.setToolTip(APP_NAME + ' · ' + self.wake_hint)
        self.style_app()
        if not self.store.all('all'):self.store.add('欢迎使用牛马便签','工作')
        self.reload_list();self.refresh_calendar()
        self.show_board()
        QTimer.singleShot(0, self.desktop.start)
        QTimer.singleShot(0, self.calendar_page.fetch_subscription)
        QTimer.singleShot(0, self.calendar_page.check_notifications)

    def style_app(self):
        self.setStyleSheet('''
        QWidget#root{background:#e9f1e6;color:#27382c;font-family:'Microsoft YaHei UI','Segoe UI';font-size:13px;}
        QFrame#sidebar{background:qlineargradient(x1:0,y1:0,x2:0.8,y2:1,stop:0 #c6e6b9,stop:1 #e4eed5);border-radius:18px;}
        QLabel#logo{font-size:23px;font-weight:800;color:#234b2b;}
        QLabel#heading{font-size:23px;font-weight:800;color:#21382b;}
        QPushButton{border:0;background:#ffffffad;border-radius:9px;padding:7px 10px;color:#2b422d;}
        QPushButton:hover{background:#c5e6bd;}
        QPushButton#nav{background:transparent;text-align:left;padding:10px 11px;}
        QPushButton#nav:hover,QPushButton#nav:checked{background:#a5cb97;border-radius:9px;}
        QPushButton#primary{background:#699e5a;color:white;font-weight:700;padding:10px 14px;}
        QPushButton#primary:hover{background:#477f3d;}
        QLineEdit,QComboBox,QDateTimeEdit{background:#ffffffc9;border:1px solid #d0e1cc;border-radius:8px;padding:8px;}
        QLineEdit#noteTitle{font-size:19px;font-weight:bold;}
        QFrame#noteListPanel{background:#f9fcf4;border-radius:14px;}
        QListWidget{background:#fafdf6;border:0;outline:0;}
        QListWidget::item{background:#e7f2e2;border-radius:10px;padding:12px;margin:3px;}
        QListWidget::item:selected{background:#b9dbaa;color:#1c4821;}
        QCalendarWidget{background:#f5faf0;border-radius:14px;}
        QCalendarWidget QAbstractItemView:enabled{background:#f5faf0;selection-background-color:#79b06b;selection-color:white;}
        QTextEdit{border:1px solid #d2e2cc;border-radius:10px;}
        ''')

    def show_board(self):
        if self.editor.save_timer.isActive():
            self.editor.save()
        self.board.refresh()
        self.stack.setCurrentWidget(self.board)

    def show_calendar(self):self.stack.setCurrentIndex(1);self.refresh_calendar()
    def go_today(self):
        self.calendar.setCurrentPage(QDate.currentDate().year(),QDate.currentDate().month())
        self.calendar.setSelectedDate(QDate.currentDate())
        self.show_date_notes(self.calendar.selectedDate())
    def calendar_page_changed(self, year, month):
        selected = self.calendar.selectedDate()
        if (selected.year(), selected.month()) != (year, month):
            first = QDate(year, month, 1)
            self.calendar.setSelectedDate(first.addDays(min(selected.day(), first.daysInMonth()) - 1))

    def calendar_context_menu(self, point):
        day = self.calendar.selectedDate()
        menu = QMenu(self)
        menu.addAction('在 ' + day.toString('yyyy-MM-dd') + ' 新建便签',
                       lambda: self.new_note_on_date(day))
        menu.exec(self.calendar.mapToGlobal(point))

    def new_calendar_note(self):
        self.new_note_on_date(self.calendar.selectedDate())

    def new_note_on_date(self, day):
        self.new_note(note_date=day.toString('yyyy-MM-dd'))

    def change_mode(self,mode):
        self.mode=mode;self.selected_category='全部';self.heading.setText({'active':'全部笔记','archive':'归档','trash':'回收站'}[mode]);self.stack.setCurrentIndex(0);self.reload_list()
    def favorites(self):self.change_mode('active');self.reload_list(favorites=True)
    def filter_category(self,name):
        self.mode='active';self.selected_category=name;self.heading.setText(name+' · 便签');self.stack.setCurrentIndex(0);self.reload_list()
    def reload_list(self,*_,keep=False,favorites=False):
        cur=self.editor.nid if hasattr(self,'editor') else None
        if not hasattr(self,'list'):return
        self.list.blockSignals(True);self.list.clear()
        for n in self.store.all(self.mode,self.selected_category,self.search.text()):
            if favorites and not n['pinned']:continue
            label=('★ ' if n['pinned'] else '') + n['title']+'\n'+n['category']+' · '+n['updated'][:16].replace('T',' ')+'\n'+n['content'][:55].replace('\n',' ')
            item=QListWidgetItem(label);item.setData(Qt.ItemDataRole.UserRole,n['id']);self.list.addItem(item)
        index=next((i for i in range(self.list.count()) if self.list.item(i).data(Qt.ItemDataRole.UserRole)==cur),0)
        if self.list.count():self.list.setCurrentRow(index)
        else:self.editor.setEnabled(False);self.editor.nid=None
        self.list.blockSignals(False)
        if self.list.count() and not keep:self.on_select(self.list.currentItem())
    def on_select(self,current,*_):
        if current:self.editor.load_note(current.data(Qt.ItemDataRole.UserRole))
    def select_id(self, nid):
        note = self.store.get(nid)
        if not note:
            return
        if self.editor.save_timer.isActive():
            self.editor.save()
        # An explicit open by ID must work even with a search or category filter.
        with QSignalBlocker(self.search):
            self.search.clear()
        mode = 'trash' if note['trashed'] else 'archive' if note['archived'] else 'active'
        self.change_mode(mode)
        for index in range(self.list.count()):
            if self.list.item(index).data(Qt.ItemDataRole.UserRole) == nid:
                self.list.setCurrentRow(index)
                return
    def new_note(self, checked=False, note_date=None, *, use_calendar=True, board_lane='doing'):
        if note_date is None and use_calendar and self.stack.currentIndex() == 1:
            note_date = self.calendar.selectedDate().toString('yyyy-MM-dd')
        category = self.selected_category if self.selected_category != '全部' else '工作'
        nid = self.store.add('新便签', category, note_date=note_date, board_lane=board_lane)
        self.select_id(nid)
        self.refresh_calendar()
        self.editor.title.selectAll()
        self.editor.title.setFocus()

    def move_to_trash(self,nid):
        n=self.store.get(nid)
        if not n:return
        if n['trashed']:
            confirm=QMessageBox.question(self,'永久删除','确定永久删除？此操作不可撤销。')
            if confirm==QMessageBox.StandardButton.Yes:self.store.destroy(nid)
        else:self.store.update(nid,trashed=1)
        if nid in self.stickies:self.stickies[nid].close()
        self.editor.nid=None;self.reload_list();self.refresh_calendar()
    def keyPressEvent(self,event):
        if event.matches(QKeySequence.StandardKey.New):self.new_note()
        elif event.key()==Qt.Key.Key_Delete and self.mode=='trash' and self.list.hasFocus():self.move_to_trash(self.editor.nid)
        else:super().keyPressEvent(event)
    def contextMenuEvent(self,e):
        m=QMenu(self)
        for label,func in [('新建便签',self.new_note),('归档当前便签',self.archive_current),
                           ('恢复所选便签',self.restore_current),('删除所选便签',lambda:self.move_to_trash(self.editor.nid))]:
            m.addAction(label).triggered.connect(func)
        m.exec(e.globalPos())
    def archive_current(self):
        if self.editor.nid:self.store.update(self.editor.nid,archived=1);self.reload_list()
    def restore_current(self):
        if self.editor.nid:self.store.update(self.editor.nid,trashed=0,archived=0);self.reload_list();self.refresh_calendar()
    def open_sticky(self,nid):
        if nid in self.stickies:self.stickies[nid].show();self.stickies[nid].raise_();return
        n=Sticky(self,nid);self.stickies[nid]=n;n.show()
    def update_sticky(self,nid):
        if nid in self.stickies:self.stickies[nid].refresh_color()
    def refresh_calendar(self):
        counts={}
        for n in self.store.all('all'):
            day=n['note_date']
            counts[day]=counts.get(day,0)+1
        self.calendar.set_note_counts(counts)
        if hasattr(self, 'board') and self.stack.currentWidget() is self.board:
            self.board.refresh()
        self.calendar_page.refresh()
        self.show_date_notes(self.calendar.selectedDate())

    def show_date_notes(self,qdate):
        if not hasattr(self,'day_notes'):return
        self.day_notes.clear()
        day=qdate.toString('yyyy-MM-dd')
        notes=[n for n in self.store.all('all') if n['note_date']==day]
        self.day_heading.setText(day+'  ·  '+str(len(notes))+' 条便签')
        for n in notes:
            it=QListWidgetItem(('★ ' if n['pinned'] else '📝 ')+n['title']+' · '+n['category'])
            it.setData(Qt.ItemDataRole.UserRole,n['id'])
            self.day_notes.addItem(it)
    def calendar_open_note(self,it):self.select_id(it.data(Qt.ItemDataRole.UserRole))
    def check_reminders(self):
        self.calendar_page.check_notifications()
        now=datetime.now().strftime('%Y-%m-%d %H:%M')
        for n in self.store.all('active'):
            if n['reminder'] and n['reminder']<=now and not n['reminded']:
                self.store.update(n['id'],reminded=1)
                self.tray.showMessage('⏰ '+n['title'],n['content'][:160] or '设定时间已到',QSystemTrayIcon.MessageIcon.Information,10000)
                QApplication.beep()
    def toggle_from_alternate_hotkey(self, _hotkey_id):
        self.f12.last_press = None
        self.toggle_show()

    def release_hotkeys(self):
        self.f12.stop()
        if self.alternate_hotkey:
            ctypes.windll.user32.UnregisterHotKey(None, 0xB121)
            self.alternate_hotkey = False
        QApplication.instance().removeNativeEventFilter(self.hotkey)

    def toggle_show(self):
        if self.isVisible() and not self.isMinimized():self.hide_all()
        else:self.show_normal()
    def hide_all(self):
        self.hidden_stickies=[nid for nid,note in self.stickies.items() if note.isVisible()]
        self.hide()
        for note in self.stickies.values():note.hide()
    def show_normal(self):
        self.show();self.showNormal();self.raise_();self.activateWindow()
        for nid in self.hidden_stickies:
            if nid in self.stickies:self.stickies[nid].show()
        self.hidden_stickies=[]
    def tray_activated(self,reason):
        if reason==QSystemTrayIcon.ActivationReason.DoubleClick:self.toggle_show()
    def closeEvent(self,e):
        self.editor.save()
        if not self.quit_real:
            e.ignore();self.hide_all();self.tray.showMessage(APP_NAME,'程序已隐藏到托盘。'+self.wake_hint,QSystemTrayIcon.MessageIcon.Information,2500)
        else:e.accept()
    def real_quit(self):
        self.editor.save()
        for sticky in list(self.stickies.values()):sticky.close()
        self.quit_real=True
        self.desktop.shutdown()
        self.tray.hide();QApplication.quit()


def main():
    if sys.platform=='win32':
        try:ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID('NiuMa.Notes.1')
        except Exception:pass
    app=QApplication(sys.argv);app.setQuitOnLastWindowClosed(False);app.setApplicationName(APP_NAME);app.setApplicationVersion(APP_VERSION)
    app.setWindowIcon(QIcon(asset('icon.ico')))
    win=MainWindow();win.show()
    sys.exit(app.exec())


if __name__=='__main__':main()
