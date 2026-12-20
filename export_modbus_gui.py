#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
昆仑触摸屏地址表生成器 - 图形界面 v8
基于 export_modbus_csv.py 核心逻辑，提供可视化操作。
仅处理 GUR/GUW/GUS 三个用户分区，基于模板CSV更新。
"""

import hashlib
import os, sys, threading, json, time

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, SCRIPT_DIR)

import export_modbus_csv as core

try:
    import tkinter as tk
    from tkinter import ttk, filedialog, messagebox, scrolledtext
except ImportError:
    print("错误: 需要 tkinter 支持")
    sys.exit(1)

try:
    from tkinterdnd2 import DND_FILES, TkinterDnD
    DND_AVAILABLE = True
except ImportError:
    DND_FILES = None
    TkinterDnD = None
    DND_AVAILABLE = False


def _user_config_dir():
    base = os.environ.get('LOCALAPPDATA') or os.path.expanduser('~')
    path = os.path.join(base, 'ModbusAddressExporter')
    try:
        os.makedirs(path, exist_ok=True)
    except OSError:
        return SCRIPT_DIR
    return path


def _enable_high_dpi(root):
    """让 Windows 在高 DPI 屏幕上按真实像素渲染 Tk 控件。"""
    if sys.platform != 'win32':
        return
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # Per-monitor DPI aware
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass
    try:
        root.tk.call('tk', 'scaling', root.winfo_fpixels('1i') / 72.0)
    except tk.TclError:
        pass


def format_processing_report(data):
    """将一次检测或生成任务的结构化结果格式化为可归档文本。"""
    stats = data.get('stats', {})
    details = data.get('details', {})
    review_items = data.get('review_items', [])
    range_violations = data.get('range_violations', [])
    csv_warnings = data.get('csv_warnings', [])
    warnings = data.get('warnings', [])

    lines = [
        '=' * 72,
        '  地址表处理报告',
        '=' * 72,
        f'生成时间: {data.get("generated_at", "")}',
        f'处理模式: {data.get("mode", "生成地址表")}',
        f'工程目录: {data.get("project", "")}',
        f'头文件: {data.get("header", "")}',
    ]
    if data.get('template'):
        lines.append(f'模板文件: {data["template"]}')
    if data.get('output'):
        lines.append(f'输出文件: {data["output"]}')
    if data.get('mode') == '生成地址表':
        strategy = '自动采用计算值' if data.get('auto_calc') else '冲突时人工审核'
        lines.append(f'地址策略: {strategy}')
        lines.append(f'模板备份: {data.get("backup_path") or "未启用"}')

    lines.extend([
        '',
        '[处理摘要]',
        f'解析字段: {data.get("field_count", 0)}',
        f'地址校验: 一致 {data.get("verified", 0)}，冲突 {data.get("conflicts", 0)}，'
        f'无注释 {data.get("unverified", 0)}，越界 {len(range_violations)}',
    ])
    if stats:
        lines.append(
            f'模板合并: 保留 {stats.get("kept", 0)}，修正 {stats.get("corrected", 0)}，'
            f'新增 {stats.get("added", 0)}，模板独有 {stats.get("preserved", 0)}，'
            f'最终 {stats.get("total", 0)}'
        )
        lines.append(
            f'条目数量: 头文件生成 {data.get("generated_count", 0)}，'
            f'原模板 {data.get("template_count", 0)}'
        )

    lines.extend(['', f'[地址审核] 共 {len(review_items)} 项'])
    if review_items:
        lines.append('行号\t字段名\t分区\t计算值\t注释值\t状态\t处理方式\t最终地址')
        for item in review_items:
            lines.append('\t'.join(str(item.get(key, '')) for key in (
                'line_no', 'name', 'section', 'calc', 'comment',
                'status', 'resolution', 'final_addr')))
    else:
        lines.append('无需要人工审核的项目。')

    lines.extend(['', f'[越界警告] 共 {len(range_violations)} 项'])
    if range_violations:
        lines.append('分区\t字段名\t来源\t地址\t有效范围')
        for item in range_violations:
            lines.append('\t'.join(str(item.get(key, '')) for key in (
                'section', 'name', 'source', 'address', 'valid_range')))
    else:
        lines.append('无。')

    lines.extend(['', f'[模板检查] 共 {len(csv_warnings)} 项'])
    lines.extend(f'- {message}' for message in csv_warnings)
    if not csv_warnings:
        lines.append('无。')

    corrected = details.get('corrected', [])
    lines.extend(['', f'[修正条目] 共 {len(corrected)} 项'])
    if corrected:
        lines.append('地址\t变量名\t变更内容')
        for item in corrected:
            lines.append(f'{item.get("addr", "")}\t{item.get("vname", "")}\t{item.get("changes", "")}')
    else:
        lines.append('无。')

    added = details.get('added', [])
    lines.extend(['', f'[新增条目] 共 {len(added)} 项'])
    if added:
        lines.append('地址\t变量名\t数据类型\t通道名称')
        for item in added:
            lines.append('\t'.join(str(item.get(key, '')) for key in (
                'addr', 'vname', 'vtype', 'ch_name')))
    else:
        lines.append('无。')

    lines.extend(['', f'[处理警告] 共 {len(warnings)} 项'])
    lines.extend(f'- {item.get("message", item)}' for item in warnings)
    if not warnings:
        lines.append('无。')

    lines.extend(['', '=' * 72, '  报告结束', '=' * 72, ''])
    return '\n'.join(lines)


def _normalized_path(path):
    return os.path.normcase(os.path.abspath(path)) if path else ''


def _file_signature(path):
    if not path or not os.path.isfile(path):
        return ''
    digest = hashlib.sha256()
    try:
        with open(path, 'rb') as source:
            for chunk in iter(lambda: source.read(1024 * 1024), b''):
                digest.update(chunk)
    except OSError:
        return ''
    return digest.hexdigest()


class ProjectSelectionDialog(tk.Toplevel):
    """多个工程被识别时，让用户明确选择一个。"""

    def __init__(self, parent, candidates):
        super().__init__(parent)
        self.title('选择工程')
        self.geometry('720x360')
        self.minsize(560, 280)
        self.result = None
        self.candidates = candidates
        self.transient(parent)
        self.grab_set()

        main = ttk.Frame(self, padding=12)
        main.pack(fill=tk.BOTH, expand=True)
        ttk.Label(main, text=f'识别到 {len(candidates)} 个工程，请选择本次使用的工程：',
                  font=('Microsoft YaHei', 10, 'bold')).pack(anchor=tk.W, pady=(0, 8))

        columns = ('name', 'project', 'header')
        self.tree = ttk.Treeview(main, columns=columns, show='headings',
                                 selectmode='browse', height=10)
        self.tree.heading('name', text='工程名称')
        self.tree.heading('project', text='工程目录')
        self.tree.heading('header', text='DataDefine.h')
        self.tree.column('name', width=130)
        self.tree.column('project', width=300)
        self.tree.column('header', width=220)
        self.tree.pack(fill=tk.BOTH, expand=True)

        for index, item in enumerate(candidates):
            name = os.path.basename(os.path.normpath(item['project'])) or item['project']
            self.tree.insert('', tk.END, iid=str(index),
                             values=(name, item['project'], item['header']))
        if candidates:
            self.tree.selection_set('0')
            self.tree.focus('0')

        buttons = ttk.Frame(main)
        buttons.pack(fill=tk.X, pady=(10, 0))
        ttk.Button(buttons, text='取消', command=self.destroy, width=10).pack(side=tk.RIGHT)
        ttk.Button(buttons, text='使用此工程', command=self._confirm,
                   width=13).pack(side=tk.RIGHT, padx=(0, 8))
        self.tree.bind('<Double-1>', lambda _event: self._confirm())
        self.bind('<Return>', lambda _event: self._confirm())
        self.bind('<Escape>', lambda _event: self.destroy())

    def _confirm(self):
        selected = self.tree.selection()
        if not selected:
            return
        self.result = self.candidates[int(selected[0])]['project']
        self.destroy()


class ConflictDialog(tk.Toplevel):

    def __init__(self, parent, conflicts, line_map=None, detect_mode=False,
                 header_path=None):
        super().__init__(parent)
        self.detect_mode = detect_mode
        self.title("地址校验冲突审核")
        self.geometry("1020x700")
        self.resizable(True, True)
        self.result = None
        self.conflicts = conflicts
        self.line_map = line_map or {}
        self.choices = {i: 'calc' for i in range(len(conflicts))}
        self._dirty = False
        self.source_lines = []
        if header_path and os.path.isfile(header_path):
            try:
                self.source_lines = core.read_header_file(header_path).splitlines()
            except OSError:
                pass
        self.search_var = tk.StringVar()
        self.status_filter_var = tk.StringVar(value='全部')
        self._build_ui()
        self.protocol('WM_DELETE_WINDOW', self._request_close)
        self.transient(parent)
        self.grab_set()

    def _build_ui(self):
        main = ttk.Frame(self, padding=10)
        main.pack(fill=tk.BOTH, expand=True)

        cnt_conflict = sum(1 for c in self.conflicts if c['status'] == 'conflict')
        cnt_unverified = sum(1 for c in self.conflicts if c['status'] == 'unverified')
        ttk.Label(main,
                  text=f'共 {len(self.conflicts)} 项 — 冲突 {cnt_conflict}, 无注释 {cnt_unverified}',
                  font=('Microsoft YaHei', 10, 'bold')).pack(anchor=tk.W)

        if self.detect_mode:
            ttk.Label(main,
                      text='检测模式 — 仅查看，不做地址选择',
                      foreground='#555').pack(anchor=tk.W, pady=(2, 6))
        else:
            ttk.Label(main,
                      text='选择一行后明确指定处理方式；手动设为跳过的项目不会被“全部处理”覆盖',
                      foreground='#555').pack(anchor=tk.W, pady=(2, 6))

        filter_frame = ttk.Frame(main)
        filter_frame.pack(fill=tk.X, pady=(6, 4))
        ttk.Label(filter_frame, text='搜索：').pack(side=tk.LEFT)
        self.search_entry = ttk.Entry(filter_frame, textvariable=self.search_var, width=30)
        self.search_entry.pack(side=tk.LEFT, padx=(0, 10))
        ttk.Label(filter_frame, text='显示：').pack(side=tk.LEFT)
        ttk.Combobox(filter_frame, textvariable=self.status_filter_var,
                     values=('全部', '仅冲突', '仅无注释'), width=10,
                     state='readonly').pack(side=tk.LEFT)
        ttk.Button(filter_frame, text='清除筛选', command=self._clear_filter,
                   width=10).pack(side=tk.LEFT, padx=6)
        self.search_var.trace_add('write', lambda *_: self._refresh_tree())
        self.status_filter_var.trace_add('write', lambda *_: self._refresh_tree())

        tree_frame = ttk.Frame(main)
        tree_frame.pack(fill=tk.BOTH, expand=True)

        columns = ('line_no','name','section','calc','comment','status','rw','ctype')
        if not self.detect_mode:
            columns = columns + ('choice',)
        self.tree = ttk.Treeview(tree_frame, columns=columns, show='headings',
                                 height=14, selectmode='extended')
        self.tree.heading('line_no', text='行号', anchor=tk.CENTER)
        self.tree.heading('name', text='字段名', anchor=tk.W)
        self.tree.heading('section', text='分区', anchor=tk.CENTER)
        self.tree.heading('calc', text='计算值', anchor=tk.CENTER)
        self.tree.heading('comment', text='注释值', anchor=tk.CENTER)
        self.tree.heading('status', text='状态', anchor=tk.CENTER)
        self.tree.heading('rw', text='读写', anchor=tk.CENTER)
        self.tree.heading('ctype', text='C类型', anchor=tk.CENTER)
        if not self.detect_mode:
            self.tree.heading('choice', text='当前选择', anchor=tk.CENTER)

        self.tree.column('line_no', width=40, anchor=tk.CENTER)
        self.tree.column('name', width=210 if self.detect_mode else 210)
        self.tree.column('section', width=50, anchor=tk.CENTER)
        self.tree.column('calc', width=65, anchor=tk.CENTER)
        self.tree.column('comment', width=65, anchor=tk.CENTER)
        self.tree.column('status', width=55, anchor=tk.CENTER)
        self.tree.column('rw', width=45, anchor=tk.CENTER)
        self.tree.column('ctype', width=55, anchor=tk.CENTER)
        if not self.detect_mode:
            self.tree.column('choice', width=90, anchor=tk.CENTER)

        vsb = ttk.Scrollbar(tree_frame, orient=tk.VERTICAL, command=self.tree.yview)
        self.tree.configure(yscrollcommand=vsb.set)
        self.tree.grid(row=0, column=0, sticky='nsew')
        vsb.grid(row=0, column=1, sticky='ns')
        tree_frame.grid_rowconfigure(0, weight=1)
        tree_frame.grid_columnconfigure(0, weight=1)

        # 行颜色
        self.tree.tag_configure('calc_tag', background='#d4edda')
        self.tree.tag_configure('cmt_tag', background='#d1ecf1')
        self.tree.tag_configure('skip_tag', background='#e2e3e5')
        self.tree.tag_configure('conflict_tag', background='#fff3cd')
        self.tree.tag_configure('unverified_tag', background='#f8f9fa')

        self._refresh_tree()

        context_frame = ttk.LabelFrame(main, text='源码位置', padding=4)
        context_frame.pack(fill=tk.X, pady=(7, 0))
        self.source_context = tk.Text(
            context_frame, height=2, wrap=tk.NONE, font=('Consolas', 9),
            relief=tk.FLAT, background='#f7f7f7')
        self.source_context.pack(fill=tk.X)
        self.source_context.configure(state=tk.DISABLED)
        self.tree.bind('<<TreeviewSelect>>', self._update_source_context)
        self.tree.bind('<Double-1>', self._on_double_click)

        if self.tree.get_children():
            first = self.tree.get_children()[0]
            self.tree.selection_set(first)
            self.tree.focus(first)
            self._update_source_context()

        if not self.detect_mode and self.tree.get_children():
            row_actions = ttk.Frame(main)
            row_actions.pack(fill=tk.X, pady=(7, 0))
            ttk.Label(row_actions, text='选中项：').pack(side=tk.LEFT)
            ttk.Button(row_actions, text='计算值', width=10,
                       command=lambda: self._set_selected_choice('calc')).pack(side=tk.LEFT, padx=3)
            ttk.Button(row_actions, text='注释值', width=10,
                       command=lambda: self._set_selected_choice('comment')).pack(side=tk.LEFT, padx=3)
            ttk.Button(row_actions, text='跳过', width=10,
                       command=lambda: self._set_selected_choice('skip')).pack(side=tk.LEFT, padx=3)
            ttk.Label(row_actions, text='  可多选；快捷键 C / M / S').pack(side=tk.LEFT)

        btn_frame = ttk.Frame(main)
        btn_frame.pack(fill=tk.X, pady=(8, 0))

        if self.detect_mode:
            ttk.Button(btn_frame, text="关闭", command=self._request_close).pack(side=tk.RIGHT, padx=8)
            ttk.Button(btn_frame, text="导出报告(TXT)", width=16,
                       command=self._export_report).pack(side=tk.RIGHT, padx=4)
        else:
            ttk.Button(btn_frame, text="取消", command=self._request_close).pack(side=tk.RIGHT, padx=8)
            ttk.Button(btn_frame, text="确认并生成", width=14,
                       command=self._on_confirm).pack(side=tk.RIGHT, padx=4)
            ttk.Button(btn_frame, text="按注释处理全部", width=15,
                       command=lambda: self._apply_all('comment')).pack(side=tk.LEFT, padx=4)
            ttk.Button(btn_frame, text="全部使用计算值", width=15,
                       command=lambda: self._apply_all('calc')).pack(side=tk.LEFT, padx=4)

        self.bind('<Control-a>', self._select_all)
        self.bind('<Control-f>', self._focus_search)
        self.bind('<Control-c>', self._copy_selected_rows)
        self.bind('<Key-c>', lambda _e: self._set_selected_choice('calc'))
        self.bind('<Key-m>', lambda _e: self._set_selected_choice('comment'))
        self.bind('<Key-s>', lambda _e: self._set_selected_choice('skip'))
        self.bind('<Escape>', lambda _e: self._request_close())
        self.bind('<Return>', lambda _e: self._on_confirm() if not self.detect_mode else self._request_close())

    def _choice_label(self, choice):
        return {'calc': '>> 计算值 <<', 'comment': '[ 注释值 ]', 'skip': '-- 跳过 --'}[choice]

    def _refresh_tree(self):
        if not hasattr(self, 'tree'):
            return
        selected = set(self.tree.selection())
        self.tree.delete(*self.tree.get_children())
        keyword = self.search_var.get().strip().lower()
        wanted = self.status_filter_var.get()
        for i, c in enumerate(self.conflicts):
            is_conflict = c['status'] == 'conflict'
            if wanted == '仅冲突' and not is_conflict:
                continue
            if wanted == '仅无注释' and is_conflict:
                continue
            haystack = ' '.join(str(c.get(k, '')) for k in ('name', 'section', 'rw', 'ctype', 'calc', 'comment')).lower()
            if keyword and keyword not in haystack:
                continue
            cmt_str = str(c['comment']) if c['comment'] else '--'
            st_str = '冲突' if is_conflict else '无注释'
            values = (str(c.get('line_no', '')), c['name'], c['section'], c['calc'], cmt_str,
                      st_str, c['rw'], c['ctype'])
            if self.detect_mode:
                tag = 'conflict_tag' if is_conflict else 'unverified_tag'
            else:
                choice = self.choices[i]
                values += (self._choice_label(choice),)
                tag = {'calc': 'calc_tag', 'comment': 'cmt_tag', 'skip': 'skip_tag'}[choice]
            self.tree.insert('', tk.END, iid=str(i), values=values, tags=(tag,))
        visible = [item for item in selected if self.tree.exists(item)]
        if visible:
            self.tree.selection_set(visible)

    def _clear_filter(self):
        self.search_var.set('')
        self.status_filter_var.set('全部')

    def _select_all(self, _event=None):
        self.tree.selection_set(self.tree.get_children())
        return 'break'

    def _focus_search(self, _event=None):
        self.search_entry.focus_set()
        self.search_entry.selection_range(0, tk.END)
        return 'break'

    def _copy_selected_rows(self, _event=None):
        selected = self.tree.selection()
        if not selected:
            self.bell()
            return 'break'
        columns = list(self.tree['columns'])
        headings = [self.tree.heading(column, 'text') for column in columns]
        rows = ['\t'.join(headings)]
        for item in selected:
            rows.append('\t'.join(str(value) for value in self.tree.item(item, 'values')))
        self.clipboard_clear()
        self.clipboard_append('\n'.join(rows))
        return 'break'

    def _update_source_context(self, _event=None):
        if not hasattr(self, 'source_context'):
            return
        selected = self.tree.selection()
        content = '未定位到源码行。'
        if selected:
            item_index = int(selected[0])
            line_no = self.conflicts[item_index].get('line_no')
            try:
                line_no = int(line_no)
            except (TypeError, ValueError):
                line_no = 0
            if line_no > 0 and self.source_lines:
                start = max(1, line_no - 1)
                end = min(len(self.source_lines), line_no)
                content = '\n'.join(
                    f'{number:>5}: {self.source_lines[number - 1]}'
                    for number in range(start, end + 1))
        self.source_context.configure(state=tk.NORMAL)
        self.source_context.delete('1.0', tk.END)
        self.source_context.insert('1.0', content)
        self.source_context.configure(state=tk.DISABLED)

    def _on_double_click(self, event):
        if self.detect_mode:
            return
        item = self.tree.identify_row(event.y)
        if not item:
            return
        index = int(item)
        self.tree.selection_set(item)
        self.tree.focus(item)
        if self.conflicts[index]['status'] != 'conflict':
            self.bell()
            return
        new_choice = 'comment' if self.choices[index] == 'calc' else 'calc'
        self.choices[index] = new_choice
        self._dirty = True
        self._refresh_tree()
        self.tree.selection_set(item)
        self._update_source_context()

    def _set_selected_choice(self, choice):
        selected = self.tree.selection()
        if not selected:
            messagebox.showinfo('提示', '请先选择一项。')
            return
        changed = 0
        for item in selected:
            i = int(item)
            if choice == 'comment' and self.conflicts[i]['status'] != 'conflict':
                continue
            if self.choices[i] != choice:
                self.choices[i] = choice
                changed += 1
        if not changed and choice == 'comment':
            messagebox.showinfo('没有注释地址', '选中项没有可采用的注释地址，请使用计算值或跳过。')
        if changed:
            self._dirty = True
        self._refresh_tree()

    def _export_report(self):
        from tkinter import filedialog, messagebox
        path = filedialog.asksaveasfilename(
            title="导出检测报告",
            defaultextension=".txt",
            filetypes=[("文本文件", "*.txt"), ("所有文件", "*.*")],
            initialfile=f"DataDefine_检测报告_{time.strftime('%Y%m%d_%H%M%S')}.txt"
        )
        if not path:
            return

        cnt_conflict = sum(1 for c in self.conflicts if c['status'] == 'conflict')
        cnt_unverified = sum(1 for c in self.conflicts if c['status'] == 'unverified')

        lines = []
        lines.append('=' * 70)
        lines.append('  DataDefine.h 地址检测报告')
        lines.append('=' * 70)
        lines.append(f'  导出时间: {time.strftime("%Y-%m-%d %H:%M:%S")}')
        lines.append(f'  检测项: {len(self.conflicts)} 项 (冲突 {cnt_conflict}, 无注释 {cnt_unverified})')
        lines.append('')
        lines.append('  {:<5} {:<45} {:<5} {:<8} {:<8} {:<6} {}'.format(
            '行号', '字段名', '分区', '计算值', '注释值', '状态', 'C类型'))
        lines.append('  ' + '-' * 90)

        for c in self.conflicts:
            cmt_str = str(c['comment']) if c['comment'] else '--'
            st_str = '冲突' if c['status'] == 'conflict' else '无注释'
            ln_str = str(c.get('line_no', ''))
            lines.append('  {:<5} {:<45} {:<5} {:<8} {:<8} {:<6} {}'.format(
                ln_str, c['name'], c['section'], c['calc'], cmt_str, st_str, c.get('ctype', '')))

        lines.append('')
        lines.append('=' * 70)
        lines.append('  检测完成')
        lines.append('=' * 70)

        content = '\n'.join(lines)
        try:
            with open(path, 'w', encoding='utf-8-sig') as f:
                f.write(content)
        except Exception as e:
            messagebox.showerror("导出失败", f"无法写入文件:\n{e}")
            return
        if messagebox.askyesno("导出成功", f"报告已保存至:\n{path}\n\n是否立即打开？"):
            try:
                os.startfile(path)
            except OSError as e:
                messagebox.showerror("打开失败", f"无法打开报告:\n{e}")

    def _apply_all(self, choice):
        changed = False
        for i, c in enumerate(self.conflicts):
            # 手动跳过 = 锁定，全局按钮不覆盖
            if self.choices[i] == 'skip':
                continue
            if choice == 'calc':
                new_choice = 'calc'
            else:  # comment
                if c['status'] == 'conflict':
                    new_choice = 'comment'
                else:  # 无注释 → 跳过
                    new_choice = 'skip'
            if self.choices[i] != new_choice:
                self.choices[i] = new_choice
                changed = True
        if changed:
            self._dirty = True
        self._refresh_tree()

    def _on_confirm(self):
        self.result = dict(self.choices)
        self._dirty = False
        self.destroy()

    def _request_close(self):
        if (not self.detect_mode and self._dirty
                and not messagebox.askyesno(
                    '放弃审核修改', '审核选择尚未确认，确定放弃这些修改吗？',
                    parent=self)):
            return
        self.destroy()


class SkipConfigDialog(tk.Toplevel):
    """无注释字段排除名单配置窗口"""

    def __init__(self, parent):
        super().__init__(parent)
        self.title("无注释字段排除名单")
        self.geometry("480x400")
        self.resizable(False, False)
        self.transient(parent)
        self.grab_set()

        main = ttk.Frame(self, padding=10)
        main.pack(fill=tk.BOTH, expand=True)

        ttk.Label(main, text="排除名单（每行一个字段名）：",
                  font=('Microsoft YaHei', 9, 'bold')).pack(anchor=tk.W)
        ttk.Label(main,
                  text="在名单内、且头文件没写地址注释的字段，自动跳过不生成。\n"
                       "有注释的不会跳过，改错也不怕。\n"
                       "例如：填了 pos，则 float pos[7];（无注释）会跳过，\n"
                       "但 float pos; // 5000（有注释）正常保留。",
                  foreground='#555').pack(anchor=tk.W, pady=(2, 6))

        self.skip_text = tk.Text(main, height=12, width=45, font=('Consolas', 10))
        self.skip_text.pack(fill=tk.BOTH, expand=True)
        self.skip_text.insert('1.0', '\n'.join(sorted(core.USER_SKIP)))

        btn = ttk.Frame(main)
        btn.pack(fill=tk.X, pady=(8, 0))
        ttk.Button(btn, text="恢复默认", command=self._reset).pack(side=tk.LEFT, padx=4)
        ttk.Button(btn, text="取消", command=self.destroy).pack(side=tk.RIGHT, padx=4)
        ttk.Button(btn, text="保存", command=self._save).pack(side=tk.RIGHT, padx=4)

    def _parse(self, text_widget):
        return [n.strip() for n in text_widget.get('1.0', 'end-1c').split('\n') if n.strip()]

    def _save(self):
        core.save_skip_config(self._parse(self.skip_text))
        core.load_skip_config()
        self.destroy()

    def _reset(self):
        core.reset_skip_config()
        core.load_skip_config()
        self.skip_text.delete('1.0', 'end')
        self.skip_text.insert('1.0', '\n'.join(sorted(core.USER_SKIP)))


class ModbusExportGUI:
    def __init__(self, root):
        self.root = root
        self.root.title("昆仑触摸屏地址表生成器")
        self.root.geometry("920x780")
        self.root.minsize(840, 700)
        self.root.resizable(True, True)
        self.root.protocol('WM_DELETE_WINDOW', self._on_close)

        try:
            self.root.iconbitmap(default='')
        except:
            pass

        self._licensed = True
        self._running = False
        self._closing = False
        self._cancel_event = threading.Event()
        self._last_output = ''
        self._last_stats = None
        self._last_report_data = None
        self._last_report_path = ''
        self._output_is_auto = True
        self._log_visible = False
        self._config_file = os.path.join(_user_config_dir(), 'path_config.json')
        self._global_profile_file = os.path.join(_user_config_dir(), 'project_profiles.json')
        self._recent_projects = []
        self._recent_templates = []
        self._profiles = {}
        self._build_ui()
        self._load_defaults()
        self._load_paths()
        self._restore_window_state()
        self._refresh_input_status()
        self._load_profiles_for_output_dir()
        current_project = self.proj_var.get().strip()
        if current_project:
            self._auto_restore_profile(current_project)
        self._focus_next_step()

    def _save_paths(self):
        cfg = {
            'proj': self.proj_var.get(),
            'template': self.template_var.get(),
            'output': self.output_var.get(),
            'output_is_auto': self._output_is_auto,
            'recent_projects': self._recent_projects[:10],
            'recent_templates': self._recent_templates[:10],
            'geometry': self.root.geometry(),
            'log_visible': self._log_visible,
        }
        try:
            with open(self._config_file, 'w', encoding='utf-8') as f:
                import json; json.dump(cfg, f, ensure_ascii=False)
        except OSError:
            pass

    def _load_paths(self):
        try:
            if os.path.exists(self._config_file):
                with open(self._config_file, 'r', encoding='utf-8') as f:
                    cfg = json.load(f)
                self._recent_projects = [p for p in cfg.get('recent_projects', []) if os.path.isdir(p)]
                self._recent_templates = [p for p in cfg.get('recent_templates', []) if os.path.isfile(p)]
                self._refresh_recent_lists()
                if cfg.get('proj') and os.path.isdir(cfg['proj']):
                    self.proj_var.set(cfg['proj'])
                if cfg.get('template') and os.path.isfile(cfg['template']):
                    self.template_var.set(cfg['template'])
                if cfg.get('output'):
                    self.output_var.set(cfg['output'])
                    self._output_is_auto = bool(cfg.get('output_is_auto', False))
                elif self.template_var.get().strip():
                    self._set_template(self.template_var.get().strip())
        except (OSError, ValueError, TypeError):
            pass

    def _restore_window_state(self):
        try:
            with open(self._config_file, 'r', encoding='utf-8') as f:
                cfg = json.load(f)
            geometry = cfg.get('geometry', '')
            if geometry and 'x' in geometry and '+' in geometry:
                self.root.geometry(geometry)
            if cfg.get('log_visible'):
                self._toggle_log(force_show=True)
        except (OSError, ValueError, TypeError):
            pass

    @staticmethod
    def _add_recent(items, path):
        path = os.path.abspath(path)
        return [path] + [p for p in items if os.path.abspath(p) != path][:9]

    def _refresh_recent_lists(self):
        if hasattr(self, 'recent_project_box'):
            self.recent_project_box.configure(values=self._recent_projects)
            self.recent_template_box.configure(values=self._recent_templates)
        if hasattr(self, 'profile_box'):
            self.profile_box.configure(values=sorted(self._profiles))

    def _profile_file(self):
        """项目档案随输出目录保存，便于与生成结果一起备份或迁移。"""
        output = self.output_var.get().strip()
        template = self.template_var.get().strip()
        directory = os.path.dirname(output) if output else os.path.dirname(template)
        return os.path.join(directory, '项目档案.json') if directory else ''

    @staticmethod
    def _read_profiles(path):
        if not path or not os.path.isfile(path):
            return {}
        try:
            with open(path, 'r', encoding='utf-8') as profile_file:
                data = json.load(profile_file)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError, TypeError):
            return {}

    @staticmethod
    def _write_profiles(path, profiles):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w', encoding='utf-8') as profile_file:
            json.dump(profiles, profile_file, ensure_ascii=False, indent=2)

    def _load_profiles_for_output_dir(self):
        path = self._profile_file()
        self._profiles = self._read_profiles(self._global_profile_file)
        self._profiles.update(self._read_profiles(path))
        self._refresh_recent_lists()

    def _build_ui(self):
        self.app_frame = tk.Frame(
            self.root, bd=0, highlightthickness=2,
            highlightbackground='#e0e4e8', highlightcolor='#e0e4e8')
        self.app_frame.pack(fill=tk.BOTH, expand=True)
        main = ttk.Frame(self.app_frame, padding=(12, 10))
        main.pack(fill=tk.BOTH, expand=True)
        self.main_frame = main

        title_frame = ttk.Frame(main)
        title_frame.pack(pady=(0, 8), fill=tk.X)
        ttk.Label(title_frame, text="昆仑触摸屏地址表生成器",
                  font=('Microsoft YaHei', 14, 'bold')).pack(side=tk.LEFT)
        self._drop_idle_text = (
            '可拖入工程、DataDefine.h 或 CSV' if DND_AVAILABLE
            else '请使用下方按钮选择文件')
        self.drop_status_var = tk.StringVar(value=self._drop_idle_text)
        self.drop_status_label = ttk.Label(
            title_frame, textvariable=self.drop_status_var, foreground='#667780')
        self.drop_status_label.pack(side=tk.LEFT, padx=14)
        ttk.Button(title_frame, text="使用帮助", command=self._show_help,
                   width=10).pack(side=tk.RIGHT)
        ttk.Button(title_frame, text="预检查", command=self._preflight_check,
                   width=10).pack(side=tk.RIGHT, padx=6)

        param_frame = ttk.LabelFrame(main, text="文件准备", padding=(10, 7))
        param_frame.pack(fill=tk.X, pady=(0, 8))
        param_frame.grid_columnconfigure(1, weight=1)

        ttk.Label(param_frame, text="项目档案", width=10).grid(
            row=0, column=0, sticky='w', pady=(1, 5))
        profile_row = ttk.Frame(param_frame)
        profile_row.grid(row=0, column=1, columnspan=4, sticky='w', pady=(1, 5))
        self.profile_box = ttk.Combobox(profile_row, values=(), width=24, state='readonly')
        self.profile_box.pack(side=tk.LEFT)
        self.profile_box.set('选择项目档案')
        self.profile_box.bind('<<ComboboxSelected>>', self._load_profile)
        ttk.Button(profile_row, text="保存当前档案", command=self._save_profile,
                   width=13).pack(side=tk.LEFT, padx=(8, 0))

        self.proj_var = tk.StringVar()
        self.proj_status_var = tk.StringVar(value='尚未选择')
        ttk.Label(param_frame, text="C 工程", width=10).grid(row=1, column=0, sticky='w', pady=3)
        self.proj_entry = ttk.Entry(param_frame, textvariable=self.proj_var)
        self.proj_entry.grid(row=1, column=1, sticky='ew', padx=(0, 8), pady=3)
        ttk.Button(param_frame, text="选择", command=self._browse_proj,
                   width=8).grid(row=1, column=2, pady=3)
        ttk.Label(param_frame, textvariable=self.proj_status_var,
                  width=22, anchor=tk.W).grid(row=1, column=3, padx=(8, 0), pady=3, sticky='w')
        self.recent_project_box = ttk.Combobox(param_frame, values=(), width=20, state='readonly')
        self.recent_project_box.grid(row=1, column=4, padx=(6, 0), pady=3)
        self.recent_project_box.set('最近工程')
        self.recent_project_box.bind('<<ComboboxSelected>>', self._choose_recent_project)

        self.template_var = tk.StringVar()
        self.template_status_var = tk.StringVar(value='尚未选择')
        ttk.Label(param_frame, text="模板 CSV", width=10).grid(row=2, column=0, sticky='w', pady=3)
        self.template_entry = ttk.Entry(param_frame, textvariable=self.template_var)
        self.template_entry.grid(row=2, column=1, sticky='ew', padx=(0, 8), pady=3)
        self.template_btn = ttk.Button(param_frame, text="选择", command=self._browse_template, width=8)
        self.template_btn.grid(row=2, column=2, pady=3)
        ttk.Label(param_frame, textvariable=self.template_status_var,
                  width=22, anchor=tk.W).grid(row=2, column=3, padx=(8, 0), pady=3, sticky='w')
        self.recent_template_box = ttk.Combobox(param_frame, values=(), width=20, state='readonly')
        self.recent_template_box.grid(row=2, column=4, padx=(6, 0), pady=3)
        self.recent_template_box.set('最近模板')
        self.recent_template_box.bind('<<ComboboxSelected>>', self._choose_recent_template)

        self.output_var = tk.StringVar()
        self.output_status_var = tk.StringVar(value='自动生成')
        ttk.Label(param_frame, text="输出文件", width=10).grid(row=3, column=0, sticky='w', pady=3)
        self.output_entry = ttk.Entry(param_frame, textvariable=self.output_var)
        self.output_entry.grid(row=3, column=1, sticky='ew', padx=(0, 8), pady=3)
        self.output_btn = ttk.Button(param_frame, text="修改", command=self._browse_output, width=8)
        self.output_btn.grid(row=3, column=2, pady=3)
        ttk.Label(param_frame, textvariable=self.output_status_var,
                  width=22, anchor=tk.W).grid(row=3, column=3, padx=(8, 0), pady=3, sticky='w')
        for entry in (self.proj_entry, self.template_entry, self.output_entry):
            entry.bind('<FocusOut>', lambda _e: self._refresh_input_status())
            entry.bind('<Return>', lambda _e: self._refresh_input_status())
        self.proj_entry.bind('<Control-l>', lambda _e: self._browse_proj() or 'break')
        self.template_entry.bind('<Control-l>', lambda _e: self._browse_template() or 'break')
        self.output_entry.bind('<Control-l>', lambda _e: self._browse_output() or 'break')

        option_frame = ttk.Frame(main)
        option_frame.pack(fill=tk.X, pady=(2, 8))
        ttk.Label(option_frame, text='处理模式：').pack(side=tk.LEFT, padx=(4, 2))
        self.mode_var = tk.StringVar(value='generate')
        mode_frame = ttk.Frame(option_frame)
        mode_frame.pack(side=tk.LEFT, padx=(0, 16))
        ttk.Radiobutton(
            mode_frame, text='生成地址表', variable=self.mode_var,
            value='generate', command=self._on_mode_change,
            style='Toolbutton').pack(side=tk.LEFT)
        ttk.Radiobutton(
            mode_frame, text='仅检测', variable=self.mode_var,
            value='detect', command=self._on_mode_change,
            style='Toolbutton').pack(side=tk.LEFT)
        self.auto_calc_var = tk.BooleanVar(value=False)
        self.auto_calc_check = ttk.Checkbutton(option_frame, text="自动采用计算地址",
                                               variable=self.auto_calc_var)
        self.auto_calc_check.pack(side=tk.LEFT, padx=(4, 16))
        self.backup_var = tk.BooleanVar(value=False)
        self.backup_check = ttk.Checkbutton(option_frame,
                                            text="生成模板备份（_backup.csv）",
                                            variable=self.backup_var)
        self.backup_check.pack(side=tk.LEFT)
        ttk.Button(option_frame, text="无注释字段排除名单",
                   command=self._show_skip_config, width=20).pack(side=tk.RIGHT, padx=2)

        self.btn_frame = ttk.Frame(main)
        self.btn_frame.pack(fill=tk.X, pady=(4, 8))
        self.run_btn = ttk.Button(self.btn_frame, text="检查并生成地址表",
                                  command=self._run, width=22)
        self.run_btn.pack(side=tk.LEFT, padx=(4, 8))
        self.cancel_btn = ttk.Button(self.btn_frame, text="取消", command=self._request_cancel,
                                     width=9)
        self.log_btn = ttk.Button(self.btn_frame, text="查看详细日志 ▾",
                                  command=self._toggle_log, width=16)
        self.log_btn.pack(side=tk.RIGHT, padx=4)

        self.progress = ttk.Progressbar(main, mode='indeterminate')

        self.result_frame = ttk.LabelFrame(main, text="处理结果", padding=9)
        self.result_summary_var = tk.StringVar(value='')
        self.result_path_var = tk.StringVar(value='')
        ttk.Label(self.result_frame, textvariable=self.result_summary_var,
                  font=('Microsoft YaHei', 10, 'bold')).pack(anchor=tk.W)
        ttk.Label(self.result_frame, textvariable=self.result_path_var,
                  foreground='#555').pack(anchor=tk.W, pady=(3, 7))
        result_btns = ttk.Frame(self.result_frame)
        result_btns.pack(fill=tk.X)
        self.open_file_btn = ttk.Button(result_btns, text="打开文件",
                                        command=self._open_output_file, width=11)
        self.open_file_btn.pack(side=tk.LEFT, padx=(0, 5))
        ttk.Button(result_btns, text="打开结果目录", command=self._open_output_dir,
                   width=13).pack(side=tk.LEFT, padx=5)
        ttk.Button(result_btns, text="复制路径", command=self._copy_output_path,
                   width=10).pack(side=tk.LEFT, padx=5)
        ttk.Button(result_btns, text="复制日志", command=self._copy_log,
                   width=10).pack(side=tk.LEFT, padx=5)
        self.export_report_btn = ttk.Button(result_btns, text="导出报告",
                                            command=self._export_processing_report,
                                            width=10, state=tk.DISABLED)
        self.export_report_btn.pack(side=tk.LEFT, padx=5)
        self.open_report_btn = ttk.Button(result_btns, text="打开报告",
                                          command=self._open_report,
                                          width=10, state=tk.DISABLED)
        self.retry_btn = ttk.Button(result_btns, text="按原设置重试", command=self._run,
                                    width=13)
        self.fix_btn = ttk.Button(result_btns, text="解决问题", width=13)

        self.log_frame = ttk.LabelFrame(main, text="详细日志", padding=4)
        self.log = scrolledtext.ScrolledText(self.log_frame, width=80, height=10,
                                             font=('Consolas', 9), wrap=tk.WORD)
        self.log.pack(fill=tk.BOTH, expand=True)
        self.log.configure(state=tk.DISABLED)

        self.status_frame = ttk.Frame(main)
        self.status_frame.pack(fill=tk.X, pady=(4, 0))
        self.status_var = tk.StringVar(value="就绪")
        ttk.Label(self.status_frame, textvariable=self.status_var, relief=tk.SUNKEN,
                  anchor=tk.W).pack(side=tk.LEFT, fill=tk.X, expand=True)
        ttk.Label(main,
                  text="※ 免责声明：本工具自动生成结果仅供参考，请务必自行核对确认。",
                  foreground='#888', font=('Microsoft YaHei', 8)).pack(pady=(2, 0))

        if DND_AVAILABLE:
            self._register_main_drop_targets()

        self.root.bind_all('<Control-Return>', lambda _e: self._run())
        self.root.bind_all('<Control-o>', lambda _e: self._open_output_file())
        self.root.bind_all('<Control-Shift-C>', lambda _e: self._copy_output_path())
        self.root.bind_all('<F5>', lambda _e: self._preflight_check())

    def _toggle_log(self, force_show=False):
        show = force_show or not self._log_visible
        self._log_visible = show
        if show:
            self.log_frame.pack(fill=tk.BOTH, expand=True, pady=(0, 6),
                                before=self.status_frame)
            self.log_btn.configure(text="收起详细日志 ▴")
        else:
            self.log_frame.pack_forget()
            self.log_btn.configure(text="查看详细日志 ▾")

    def _register_main_drop_targets(self):
        """将当前主窗口的所有控件注册为同一个文件拖拽入口。"""
        pending = [self.root]
        registered = set()
        while pending:
            widget = pending.pop()
            # ScrolledText 的字符串表示是外层 Frame，实际文本控件由 _w 标识。
            widget_id = getattr(widget, '_w', str(widget))
            if widget_id in registered:
                continue
            registered.add(widget_id)
            try:
                widget.drop_target_register(DND_FILES)
                widget.dnd_bind('<<Drop>>', self._on_drop)
                widget.dnd_bind('<<DropEnter>>', self._on_drop_enter)
                widget.dnd_bind('<<DropLeave>>', self._on_drop_leave)
            except (AttributeError, tk.TclError):
                pass
            try:
                pending.extend(widget.winfo_children())
            except tk.TclError:
                pass

    def _on_drop(self, event):
        if self._running:
            self._on_drop_leave(None)
            self.status_var.set('任务运行中，暂不接收新的文件')
            return 'break'
        try:
            paths = list(self.root.tk.splitlist(event.data))
        except (tk.TclError, TypeError):
            paths = [event.data]
        self._handle_drop_paths(paths)
        return 'break'

    def _on_drop_enter(self, _event):
        if self._running:
            self.drop_status_var.set('任务运行中，暂不接收文件')
            self.drop_status_label.configure(foreground='#667780')
            return
        self.app_frame.configure(highlightbackground='#1976d2')
        self.drop_status_var.set('松开以识别文件')
        self.drop_status_label.configure(foreground='#1976d2')

    def _on_drop_leave(self, _event):
        self.app_frame.configure(highlightbackground='#e0e4e8')
        self.drop_status_var.set(self._drop_idle_text)
        self.drop_status_label.configure(foreground='#667780')

    def _handle_drop_paths(self, paths):
        self._on_drop_leave(None)
        clean = [os.path.abspath(p.strip()) for p in paths if p and p.strip()]
        project_candidates = []
        csv_candidates = []
        unsupported = []
        for path in clean:
            if os.path.isdir(path):
                discovered = self._discover_project_candidates(path)
                if discovered:
                    project_candidates.extend(discovered)
                else:
                    unsupported.append(path)
            elif os.path.isfile(path):
                name = os.path.basename(path).lower()
                if name == 'datadefine.h':
                    project_candidates.append({
                        'project': self._project_root_from_header(path),
                        'header': path,
                    })
                elif path.lower().endswith('.csv'):
                    csv_candidates.append(path)
                else:
                    unsupported.append(path)
            else:
                unsupported.append(path)

        unique_projects = {}
        for item in project_candidates:
            unique_projects[_normalized_path(item['project'])] = item
        project_candidates = sorted(
            unique_projects.values(), key=lambda item: _normalized_path(item['project']))

        selected_project = None
        if len(project_candidates) == 1:
            selected_project = project_candidates[0]['project']
        elif len(project_candidates) > 1:
            dialog = ProjectSelectionDialog(self.root, project_candidates)
            self.root.wait_window(dialog)
            selected_project = dialog.result
        if selected_project:
            self._set_project(selected_project)
        if csv_candidates:
            self._set_template(csv_candidates[0])

        accepted = int(bool(selected_project)) + int(bool(csv_candidates))
        if accepted:
            parts = []
            if selected_project:
                parts.append('工程')
            if csv_candidates:
                parts.append('模板 CSV')
            self.status_var.set('已识别：' + '、'.join(parts))
        if len(csv_candidates) > 1:
            self.status_var.set('识别到多个模板，已采用拖入列表中的第一个')
        elif unsupported and not accepted:
            messagebox.showwarning("无法识别", "请拖入包含 DataDefine.h 的工程文件夹、DataDefine.h 或 CSV 文件。")
        self._refresh_input_status()
        self._focus_next_step()

    @staticmethod
    def _project_root_from_header(header_path):
        current = os.path.dirname(os.path.abspath(header_path))
        while True:
            if os.path.basename(current).lower() == 'code':
                return os.path.dirname(current)
            parent = os.path.dirname(current)
            if parent == current:
                return os.path.dirname(os.path.abspath(header_path))
            current = parent

    def _discover_project_candidates(self, directory):
        candidates = []
        ignored = {'.git', 'build', 'dist', 'sdk', 'tool', 'cmake',
                   'linker', 'openocd', '__pycache__'}
        for root, dirs, files in os.walk(directory):
            dirs[:] = [name for name in dirs if name.lower() not in ignored]
            for filename in files:
                if filename.lower() != 'datadefine.h':
                    continue
                header = os.path.join(root, filename)
                candidates.append({
                    'project': self._project_root_from_header(header),
                    'header': header,
                })
                if len(candidates) >= 100:
                    return candidates
        return candidates

    def _set_project(self, path, auto_restore=True):
        path = os.path.abspath(path)
        self._hide_result()
        self.proj_var.set(path)
        self._recent_projects = self._add_recent(self._recent_projects, path)
        self._refresh_recent_lists()
        restored = self._auto_restore_profile(path) if auto_restore else False
        self._refresh_input_status()
        if not restored:
            self._focus_next_step()

    def _set_template(self, path):
        path = os.path.abspath(path)
        self._hide_result()
        self.template_var.set(path)
        self._recent_templates = self._add_recent(self._recent_templates, path)
        self._refresh_recent_lists()
        if self._output_is_auto or not self.output_var.get().strip():
            base, ext = os.path.splitext(path)
            self.output_var.set(f'{base}_updated{ext or ".csv"}')
            self._output_is_auto = True
        self._load_profiles_for_output_dir()
        self._refresh_input_status()
        binding = self._template_binding_conflict(self.proj_var.get().strip(), path)
        if binding:
            self.status_var.set(binding)
        self._focus_next_step()

    def _choose_recent_project(self, _event=None):
        path = self.recent_project_box.get()
        if os.path.isdir(path):
            self._set_project(path)

    def _choose_recent_template(self, _event=None):
        path = self.recent_template_box.get()
        if os.path.isfile(path):
            self._set_template(path)

    def _save_profile(self):
        name = self.proj_var.get().strip()
        if not name:
            messagebox.showinfo('提示', '请先选择工程，再保存项目档案。')
            return
        name = os.path.basename(os.path.normpath(name)) or '未命名工程'
        base_name = name
        index = 2
        while name in self._profiles and self._profiles[name].get('proj') != self.proj_var.get().strip():
            name = f'{base_name} ({index})'
            index += 1
        profile = {
            'proj': self.proj_var.get().strip(), 'template': self.template_var.get().strip(),
            'output': self.output_var.get().strip(), 'output_is_auto': self._output_is_auto,
            'auto_calc': self.auto_calc_var.get(), 'backup': self.backup_var.get(),
            'mode': self.mode_var.get(),
            'template_signature': _file_signature(self.template_var.get().strip()),
            'updated_at': time.strftime('%Y-%m-%d %H:%M:%S'),
        }
        profile_file = self._profile_file()
        if not profile_file or not os.path.isdir(os.path.dirname(profile_file)):
            messagebox.showwarning('无法保存', '请先设置一个有效的模板或输出文件路径。')
            return
        try:
            self._profiles[name] = profile
            self._write_profiles(profile_file, self._profiles)
            self._write_profiles(self._global_profile_file, self._profiles)
        except OSError as e:
            messagebox.showerror('保存失败', f'无法写入项目档案：\n{e}')
            return
        self._refresh_recent_lists()
        self.profile_box.set(name)
        self._save_paths()
        self.status_var.set(f'已保存项目档案：{name}')

    def _load_profile(self, _event=None):
        name = self.profile_box.get()
        profile = self._profiles.get(name)
        if not profile:
            return
        self._apply_profile(name, profile, automatic=False)

    def _apply_profile(self, name, profile, automatic=False):
        project = profile.get('proj', '')
        template = profile.get('template', '')
        output = profile.get('output', '')
        if project and os.path.isdir(project):
            self.proj_var.set(project)
            self._recent_projects = self._add_recent(self._recent_projects, project)
        if template and os.path.isfile(template):
            self.template_var.set(template)
            self._recent_templates = self._add_recent(self._recent_templates, template)
        elif automatic:
            self.template_var.set('')
        if output and os.path.isdir(os.path.dirname(output) or '.'):
            self.output_var.set(output)
            self._output_is_auto = bool(profile.get('output_is_auto', True))
        elif self.template_var.get().strip():
            base, ext = os.path.splitext(self.template_var.get().strip())
            self.output_var.set(f'{base}_updated{ext or ".csv"}')
            self._output_is_auto = True
        elif automatic:
            self.output_var.set('')
            self._output_is_auto = True
        self.auto_calc_var.set(bool(profile.get('auto_calc', False)))
        self.backup_var.set(bool(profile.get('backup', False)))
        self.mode_var.set(profile.get('mode', 'generate'))
        self._on_mode_change(focus=False)
        self._load_profiles_for_output_dir()
        self.profile_box.set(name)
        self._refresh_recent_lists()
        self._refresh_input_status()
        prefix = '已自动恢复' if automatic else '已载入'
        self.status_var.set(f'{prefix}项目档案：{name}')
        self._focus_next_step()

    def _auto_restore_profile(self, project):
        project_key = _normalized_path(project)
        matches = [
            (name, profile) for name, profile in self._profiles.items()
            if _normalized_path(profile.get('proj', '')) == project_key
        ]
        if not matches:
            return False
        name, profile = max(
            matches, key=lambda item: item[1].get('updated_at', ''))
        self._apply_profile(name, profile, automatic=True)
        return True

    def _template_binding_conflict(self, project, template):
        if not project or not template or not os.path.isfile(template):
            return ''
        project_key = _normalized_path(project)
        template_key = _normalized_path(template)
        signature = _file_signature(template)
        for name, profile in self._profiles.items():
            other_project = profile.get('proj', '')
            if not other_project or _normalized_path(other_project) == project_key:
                continue
            same_path = _normalized_path(profile.get('template', '')) == template_key
            same_content = bool(
                signature and profile.get('template_signature') == signature)
            if same_path or same_content:
                other_name = os.path.basename(os.path.normpath(other_project)) or name
                return f'模板绑定提醒：该模板已用于工程“{other_name}”'
        return ''

    def _preflight_check(self):
        """在写入前即时验证工程、模板及输出位置，并给出可执行的结论。"""
        self._refresh_input_status()
        problems = []
        proj = self.proj_var.get().strip()
        template = self.template_var.get().strip()
        output = self.output_var.get().strip()
        binding_warning = ''
        if not proj or not os.path.isdir(proj):
            problems.append('工程目录无效。')
        elif not core.find_header(proj):
            problems.append('工程中未找到 DataDefine.h。')
        if not self._is_detect_mode():
            if not template or not os.path.isfile(template):
                problems.append('模板 CSV 不存在。')
            elif not template.lower().endswith('.csv'):
                problems.append('模板不是 CSV 文件。')
            else:
                try:
                    warnings = core.check_csv_health(template)
                    problems.extend('模板警告：' + w for w in warnings[:5])
                except Exception as e:
                    problems.append(f'模板无法读取：{e}')
                binding_warning = self._template_binding_conflict(proj, template)
            if output and not os.path.isdir(os.path.dirname(output) or '.'):
                problems.append('输出目录不存在。')
        if problems:
            self.status_var.set('预检查发现问题')
            self._toggle_log(force_show=True)
            for item in problems:
                self._log(item, error=True)
            if not proj or not os.path.isdir(proj) or not core.find_header(proj):
                action_label, action = '重新选择工程', self._browse_proj
            elif not self._is_detect_mode() and (
                    not template or not os.path.isfile(template)
                    or not template.lower().endswith('.csv')):
                action_label, action = '重新选择模板', self._browse_template
            elif output and not os.path.isdir(os.path.dirname(output) or '.'):
                action_label, action = '修改输出路径', self._browse_output
            else:
                action_label, action = '重新选择模板', self._browse_template
            self._show_actionable_error(
                f'预检查发现 {len(problems)} 个问题', problems[0],
                action_label, action)
            messagebox.showwarning('预检查完成', '发现以下问题：\n\n' + '\n'.join(problems))
        else:
            if binding_warning:
                self.status_var.set('预检查通过，但请确认模板归属')
                messagebox.showwarning(
                    '模板绑定提醒',
                    f'{binding_warning}\n\n如果确认这是当前工程刚导出的模板，可以继续处理。')
            else:
                self.status_var.set('预检查通过，可以开始处理')
                messagebox.showinfo('预检查通过', '工程、模板和输出路径均可用，可以开始处理。')
            self._focus_next_step()

    def _refresh_input_status(self):
        proj = self.proj_var.get().strip()
        template = self.template_var.get().strip()
        output = self.output_var.get().strip()
        detect = self._is_detect_mode()

        project_ok = bool(proj and os.path.isdir(proj) and core.find_header(proj))
        if not proj:
            self.proj_status_var.set('尚未选择')
        elif project_ok:
            self.proj_status_var.set('已找到 DataDefine.h')
        elif os.path.isdir(proj):
            self.proj_status_var.set('未找到 DataDefine.h')
        else:
            self.proj_status_var.set('路径无效')

        template_ok = bool(template and os.path.isfile(template) and template.lower().endswith('.csv'))
        if detect:
            self.template_status_var.set('检测模式，无需模板')
            self.output_status_var.set('不生成文件')
        elif not template:
            self.template_status_var.set('尚未选择')
        elif template_ok:
            binding = self._template_binding_conflict(proj, template)
            self.template_status_var.set('已绑定其他工程' if binding else 'CSV 文件已就绪')
        else:
            self.template_status_var.set('文件无效')

        if not detect:
            if not output:
                self.output_status_var.set('选择模板后自动生成')
            elif os.path.isdir(os.path.dirname(output) or '.'):
                self.output_status_var.set('自动命名' if self._output_is_auto else '自定义路径')
            else:
                self.output_status_var.set('输出目录不存在')

        can_run = project_ok and (detect or template_ok) and not self._running
        self.run_btn.configure(
            state=tk.NORMAL if can_run else tk.DISABLED,
            text='检测 DataDefine.h' if detect else '检查并生成地址表')

    def _request_cancel(self):
        if self._running:
            self._cancel_event.set()
            self.cancel_btn.configure(state=tk.DISABLED)
            self.status_var.set('正在取消...')

    def _cancelled(self):
        return self._cancel_event.is_set()

    def _show_result(self, summary, path='', allow_open=True):
        self.result_summary_var.set(summary)
        self.result_path_var.set(path)
        self.open_file_btn.configure(state=tk.NORMAL if allow_open and path else tk.DISABLED)
        self.export_report_btn.configure(
            state=tk.NORMAL if self._last_report_data else tk.DISABLED)
        if self._last_report_path and os.path.isfile(self._last_report_path):
            self.open_report_btn.configure(state=tk.NORMAL)
            if not self.open_report_btn.winfo_ismapped():
                self.open_report_btn.pack(side=tk.LEFT, padx=5)
        else:
            self.open_report_btn.configure(state=tk.DISABLED)
            self.open_report_btn.pack_forget()
        self.retry_btn.pack_forget()
        self.fix_btn.pack_forget()
        if not self.result_frame.winfo_ismapped():
            self.result_frame.pack(fill=tk.X, pady=(0, 8), before=self.status_frame)

    def _show_actionable_error(self, summary, detail, action_label, callback):
        """在结果区保留错误原因，并提供一个直接解决问题的入口。"""
        self._show_result(summary, detail, allow_open=False)
        self.fix_btn.configure(text=action_label, command=callback)
        self.fix_btn.pack(side=tk.LEFT, padx=5)
        try:
            self.fix_btn.focus_set()
        except tk.TclError:
            pass

    def _focus_next_step(self):
        """把键盘焦点放到当前流程中最有用的下一个控件。"""
        if self._running or self._closing:
            return
        project = self.proj_var.get().strip()
        project_ok = bool(project and os.path.isdir(project) and core.find_header(project))
        template = self.template_var.get().strip()
        template_ok = bool(
            template and os.path.isfile(template) and template.lower().endswith('.csv'))
        if not project_ok:
            target = self.proj_entry
        elif not self._is_detect_mode() and not template_ok:
            target = self.template_entry
        else:
            target = self.run_btn
        self.root.after_idle(target.focus_set)

    def _hide_result(self):
        self.result_frame.pack_forget()

    def _load_defaults(self):
        cwd = os.getcwd()
        if core.find_header(cwd):
            self.proj_var.set(cwd)

        # 自动检测工程目录
        for d in os.listdir(cwd):
            full = os.path.join(cwd, d)
            if os.path.isdir(full):
                for sub in ['Code/APP/DataDefine.h', 'Code/APP/datadefine.h',
                            'Code/App/DataDefine.h', 'Code/App/datadefine.h']:
                    if os.path.exists(os.path.join(full, sub)):
                        self.proj_var.set(full)
                        break

        # 自动检测模板CSV
        for name in ['ModbusRTU_地址从0开始_串口.csv',
                     'ModbusRTU_地址从0开始_串口_1.csv']:
            p = os.path.join(cwd, name)
            if os.path.exists(p):
                self._set_template(p)
                break

    def _browse_proj(self):
        d = filedialog.askdirectory(title="选择包含 DataDefine.h 的工程目录")
        if d:
            candidates = self._discover_project_candidates(d)
            unique = {}
            for item in candidates:
                unique[_normalized_path(item['project'])] = item
            candidates = sorted(
                unique.values(), key=lambda item: _normalized_path(item['project']))
            if len(candidates) > 1:
                dialog = ProjectSelectionDialog(self.root, candidates)
                self.root.wait_window(dialog)
                if dialog.result:
                    self._set_project(dialog.result)
            elif candidates:
                self._set_project(candidates[0]['project'])
            else:
                self._set_project(d)

    def _browse_template(self):
        f = filedialog.askopenfilename(
            title="选择模板CSV文件（必填）",
            filetypes=[("CSV文件", "*.csv"), ("所有文件", "*.*")]
        )
        if f:
            self._set_template(f)

    def _browse_output(self):
        f = filedialog.asksaveasfilename(
            title="设置输出文件路径",
            defaultextension=".csv",
            filetypes=[("CSV文件", "*.csv"), ("所有文件", "*.*")],
            initialfile="ModbusRTU_地址从0开始_串口.csv"
        )
        if f:
            self._hide_result()
            self.output_var.set(f)
            self._output_is_auto = False
            self._load_profiles_for_output_dir()
            self._refresh_input_status()

    def _is_detect_mode(self):
        return self.mode_var.get() == 'detect'

    def _on_mode_change(self, focus=True):
        if self._is_detect_mode():
            self.template_entry.configure(state=tk.DISABLED)
            self.template_btn.configure(state=tk.DISABLED)
            self.output_entry.configure(state=tk.DISABLED)
            self.output_btn.configure(state=tk.DISABLED)
            self.auto_calc_check.configure(state=tk.DISABLED)
            self.backup_check.configure(state=tk.DISABLED)
        else:
            self.template_entry.configure(state=tk.NORMAL)
            self.template_btn.configure(state=tk.NORMAL)
            self.output_entry.configure(state=tk.NORMAL)
            self.output_btn.configure(state=tk.NORMAL)
            self.auto_calc_check.configure(state=tk.NORMAL)
            self.backup_check.configure(state=tk.NORMAL)
        self._refresh_input_status()
        if focus:
            self._focus_next_step()

    def _show_skip_config(self):
        SkipConfigDialog(self.root)

    def _show_help(self):
        help_win = tk.Toplevel(self.root)
        help_win.title("使用帮助")
        help_win.geometry("800x680")
        help_win.resizable(True, True)

        text = scrolledtext.ScrolledText(help_win, width=80, height=32,
                                         font=('Microsoft YaHei', 10), wrap=tk.WORD)
        text.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)

        content = """\
【功能说明】

  根据C工程里的 DataDefine.h，在已有的 MCGS 模板 CSV 基础上
  自动补充缺失的变量、修正模板中类型不对的变量。

  只处理三个用户数据区（Read.User / Write.User / Save.User），
  系统分区和模板自带的其它条目原样保留。新条目追加在末尾，
  不会打乱原有通道编号，HMI 已绑定的变量不受影响。


【使用方法】

  第1步：MCGS Pro → 设备窗口 → ModbusRTU → 设备信息导出

  第2步：将工程文件夹、DataDefine.h 和模板 CSV 拖入主窗口
         也可以使用“选择工程”和“选择模板”按钮
         如果一个目录中识别到多个工程，会先弹出列表供选择
         选择曾保存过的工程时，会自动恢复其模板、输出路径和选项

  第3步：确认工程和模板均显示“已就绪”

  第4步：点击“检查并生成地址表”

  处理模式：使用主界面的“生成地址表 / 仅检测”分段按钮切换。
  仅检测模式无需模板，只分析 DataDefine.h 中的地址一致性，
  不生成 CSV，适合快速审查头文件。

  第5步：如有地址冲突弹窗，逐行确认或使用全局按钮：
         · 选中一行，再点击“计算值”“注释值”或“跳过”
         · 双击冲突行可在“计算值”和“注释值”之间快速切换
         · 选中结果后，窗口底部会显示对应的一至两行源码
         · 手动设为跳过的项目不会被“全部处理”覆盖
         ·“全部使用计算值”会将其余项目统一设为计算值
         ·“按注释处理全部”会让冲突项使用注释值、无注释项跳过
         · 完成选择后点击“确认并生成”

  第6步：MCGS Pro → 设备窗口 → ModbusRTU → 导入变量表


【常见问题】

  1. 提示“未找到 DataDefine.h”
     请拖入完整工程文件夹，或直接拖入 DataDefine.h 文件。
     如果手工填写路径，请确认文件仍在该目录内。

  2. 提示“模板无法识别”或模板检查有警告
     请重新从当前触摸屏程序的 MCGS Pro 中导出设备信息，
     不要使用手工新建的 CSV，也不要混用其他触摸屏程序的模板。
     如果显示“已绑定其他工程”，请重新从当前触摸屏工程导出模板；
     确认模板来源无误时，也可以在运行前的提醒中选择继续。

  3. 输出文件被占用
     请先关闭 Excel、记事本或其他正在打开结果文件的程序。
     如果文件仍被占用，程序会自动使用带时间的文件名另存。


【重要注意事项】

  ⚠ 一个模板只能用于一个触摸屏程序
    从程序A导出的模板，生成的文件只能导回程序A。
    不同程序必须各自导出→各自生成→各自导回。混用会通道错乱。

  ⚠ 导出前先确认模板能正常导入 MCGS
    单独导入一次没有问题，再作为模板使用。

  ☐ “自动采用计算地址” — 勾选后跳过冲突审核，直接生成
  ☐ “生成模板备份（_backup.csv）” — 生成前复制模板，默认关闭
  【无注释字段排除名单】— 配置哪些字段名在无注释时自动跳过
    仅对头文件中没写地址注释的字段生效（如 // 500）。
    有注释的字段即使在名单中也不会被跳过，改错也不怕。
    例如加了 pos：float pos[7];（无注释）会跳过；
    但 float pos; // 5000（有注释）正常保留。
"""

        text.insert(tk.END, content)
        text.configure(state=tk.DISABLED)

        ttk.Button(help_win, text="关闭", command=help_win.destroy).pack(pady=(0, 10))

    def _run(self):
        proj = self.proj_var.get().strip()
        if not proj or not os.path.isdir(proj) or not core.find_header(proj):
            detail = '未找到 DataDefine.h。请重新选择完整工程目录。'
            self._show_actionable_error(
                '工程无法使用', detail, '重新选择工程', self._browse_proj)
            messagebox.showerror("工程无法使用", detail)
            return

        template = self.template_var.get().strip()
        detect_mode = self._is_detect_mode()
        if not detect_mode and (not template or not os.path.isfile(template)):
            detail = '请重新选择 MCGS 导出的模板 CSV，或切换为“仅检测”。'
            self._show_actionable_error(
                '缺少模板 CSV', detail, '重新选择模板', self._browse_template)
            messagebox.showerror("缺少模板 CSV", detail)
            return
        output = self.output_var.get().strip()
        if not detect_mode and output and not os.path.isdir(os.path.dirname(output) or '.'):
            detail = '输出目录不存在，请重新设置输出文件位置。'
            self._show_actionable_error(
                '输出路径无法使用', detail, '修改输出路径', self._browse_output)
            messagebox.showerror('输出路径无法使用', detail)
            return
        if not detect_mode:
            binding = self._template_binding_conflict(proj, template)
            if binding and not messagebox.askyesno(
                    '确认模板归属',
                    f'{binding}\n\n模板混用可能导致通道错乱。确认仍要继续吗？'):
                self.template_entry.focus_set()
                return

        self._running = True
        self._cancel_event.clear()
        self._last_output = ''
        self._last_stats = None
        self._last_report_data = None
        self._last_report_path = ''
        self._hide_result()
        self.export_report_btn.configure(state=tk.DISABLED)
        self.open_report_btn.configure(state=tk.DISABLED)
        self.open_report_btn.pack_forget()
        self.run_btn.configure(state=tk.DISABLED, text="运行中...")
        self.cancel_btn.configure(state=tk.NORMAL)
        self.cancel_btn.pack(side=tk.LEFT)
        self.progress.pack(fill=tk.X, pady=(0, 6), before=self.status_frame)
        self.progress.configure(mode='determinate', value=0, maximum=100)
        self.status_var.set("[1/6] 正在解析...")
        self._clear_log()

        # 保存路径
        self._save_paths()

        params = {
            'proj': proj,
            'template': template,
            'output': self.output_var.get().strip() or None,
            'auto_calc': self.auto_calc_var.get(),
            'backup': self.backup_var.get(),
            'detect': detect_mode,
            'encoding': 'gb18030',
        }

        t = threading.Thread(target=self._run_thread, args=(params,), daemon=True)
        t.start()

    def _set_progress(self, val, msg):
        def _do():
            self.progress.configure(value=val)
            self.status_var.set(msg)
        if not self._closing:
            self.root.after(0, _do)

    def _run_thread(self, params):
        outcome = 'error'
        try:
            outcome = self._run_core(params)
        except SystemExit as e:
            self._log(f'处理失败: {e}', error=True)
        except Exception as e:
            self._log(f'处理失败: {e}', error=True)
            import traceback
            self._log(traceback.format_exc(), error=True)
        finally:
            if not self._closing:
                self.root.after(0, lambda: self._run_done(outcome))

    def _run_core(self, params):
        proj = params['proj']
        template = params['template']

        # 查找头文件
        hp = core.find_header(proj)
        if not hp:
            self._log(f'错误: 在 {proj} 中找不到 DataDefine.h', error=True)
            return 'error'

        detect_mode = params.get('detect', False)
        csv_warnings = []
        backup_path = ''

        self._log(f'工程: {proj}')
        self._log(f'头文件: {hp}')
        if detect_mode:
            self._log('模式: 检测模式（仅分析，不生成CSV）')
        else:
            self._log(f'模板CSV: {template}')

        if not detect_mode:
            # 输出路径
            if params['output']:
                out_path = params['output']
            else:
                base, ext = os.path.splitext(template)
                out_path = f'{base}_updated{ext}'

            if os.path.abspath(template) == os.path.abspath(out_path):
                base, ext = os.path.splitext(out_path)
                out_path = f'{base}_updated{ext}'
                self._log(f'注意: 输入=输出，自动另存为 {os.path.basename(out_path)}')

            self._log(f'输出: {out_path}')

            # 健康检查模板
            self._log('模板健康检查...')
            csv_warnings = core.check_csv_health(template)
            if csv_warnings:
                for w in csv_warnings:
                    self._log(f'  [警告] {w}', error=True)
            else:
                self._log('  模板健康检查通过')

            # 备份
            if params.get('backup', True):
                bak = core.backup_file(template)
                if bak:
                    backup_path = bak
                    self._log(f'已备份模板: {os.path.basename(bak)}')

        if self._cancelled():
            return 'cancelled'

        # 解析头文件
        self._set_progress(10, '[2/6] 解析头文件...')
        self._log('正在解析头文件...')
        raw_text = core.read_header_file(hp)
        lines = core.preprocess_lines(raw_text)
        macros = core.extract_macros(lines)
        typedefs = core.parse_typedefs(lines)

        user_bodies = core.find_user_struct_bodies(lines, macros)
        if not user_bodies:
            self._log('错误: 找不到GUR/GUW/GUS用户分区', error=True)
            return 'error'

        # 收集字段
        all_fields = []
        for tag, (body, base) in user_bodies.items():
            rw = '只读' if tag == 'GUR' else '读写'
            for fi in core._traverse_struct_body(body, base, typedefs, macros, rw, tag):
                all_fields.append(fi)

        self._set_progress(30, '[3/6] 地址校验...')
        self._log(f'从头文件解析到 {len(all_fields)} 个字段')

        # 地址校验
        auto_calc = params['auto_calc']
        entries, conflict_cnt, unverified_cnt = core.verify_fields(all_fields, auto_calc=auto_calc)

        # 行号定位
        line_map = core.annotate_line_numbers(entries, hp)

        # 越界检查
        section_bases = {tag: base for tag, (body, base) in user_bodies.items()}
        range_violations = core.check_range_violations(all_fields, section_bases, macros)
        range_report_items = [
            {
                'section': fi.section,
                'name': fi.name,
                'source': '计算地址' if src == 'calc' else '注释地址',
                'address': addr,
                'valid_range': rng,
            }
            for fi, addr, rng, src in range_violations
        ]
        if range_violations:
            self._log(f'⚠ 越界地址警告 ({len(range_violations)} 处):', error=True)
            for fi, addr, rng, src in range_violations[:20]:
                self._log(f'  {src}地址 {addr} 超出 {fi.section} 范围 {rng}: {fi.name}', error=True)
            if len(range_violations) > 20:
                self._log(f'  ... 还有 {len(range_violations)-20} 处', error=True)

        verified_cnt = len(entries) - conflict_cnt - unverified_cnt
        self._log(f'地址校验: {verified_cnt} 一致, {conflict_cnt} 冲突, {unverified_cnt} 无注释')

        def collect_review_items(read_only=False):
            result = []
            for entry_index, entry in enumerate(entries):
                if entry.status not in ('conflict', 'unverified'):
                    continue
                if read_only:
                    resolution = '仅检测'
                    final_addr = '--'
                elif entry.user_choice == 'skip' or entry.user_choice is None:
                    resolution = '跳过'
                    final_addr = '--'
                elif (entry.status == 'conflict' and entry.comment_addr is not None
                      and entry.user_choice == entry.comment_addr):
                    resolution = '采用注释值'
                    final_addr = entry.comment_addr
                else:
                    resolution = '采用计算值'
                    final_addr = entry.calc_addr
                result.append({
                    'line_no': line_map.get(entry_index, ''),
                    'name': entry.field.name,
                    'section': entry.field.section,
                    'calc': entry.calc_addr,
                    'comment': entry.comment_addr if entry.comment_addr is not None else '--',
                    'status': '冲突' if entry.status == 'conflict' else '无注释',
                    'resolution': resolution,
                    'final_addr': final_addr,
                })
            return result

        if self._cancelled():
            return 'cancelled'

        # 冲突审核
        if detect_mode:
            # 检测模式：不管 auto_calc，一律弹窗展示（只读）
            if conflict_cnt > 0 or unverified_cnt > 0:
                summary = core.get_conflict_summary(entries, line_map)
                if summary:
                    self._log(f'弹出检测报告窗口 ({len(summary)} 项)...')

                    def show_detect_dialog():
                        dlg = ConflictDialog(
                            self.root, summary, line_map,
                            detect_mode=True, header_path=hp)
                        self.root.wait_window(dlg)

                    self.root.after(0, show_detect_dialog)
        elif auto_calc:
            if conflict_cnt > 0 or unverified_cnt > 0:
                self._log(f'自动使用计算值：已自动处理 {conflict_cnt + unverified_cnt} 项')
            # verify_fields 已设置 user_choice = calc_addr，无需额外处理
        elif conflict_cnt > 0 or unverified_cnt > 0:
            summary = core.get_conflict_summary(entries, line_map)
            if summary:
                self._log(f'弹出审核窗口 ({len(summary)} 项待确认)...')

                result_holder = [False]  # False=等待, None=取消, dict=确认

                def show_dialog():
                    dlg = ConflictDialog(
                        self.root, summary, line_map, header_path=hp)
                    self.root.wait_window(dlg)
                    result_holder[0] = dlg.result  # None=取消 or dict=确认

                self.root.after(0, show_dialog)
                while result_holder[0] is False:
                    time.sleep(0.1)

                user_choices = result_holder[0]
                if user_choices is None:
                    self._log('用户取消了导出', error=True)
                    return 'cancelled'

                conflict_list = [e for e in entries if e.status in ('conflict', 'unverified')]
                accept_calc = sum(1 for v in user_choices.values() if v == 'calc')
                accept_cmt = sum(1 for v in user_choices.values() if v == 'comment')
                accept_skip = sum(1 for v in user_choices.values() if v == 'skip')

                for idx, choice in user_choices.items():
                    if 0 <= idx < len(conflict_list):
                        e = conflict_list[idx]
                        if choice == 'calc':
                            e.user_choice = e.calc_addr
                        elif choice == 'comment' and e.comment_addr is not None:
                            e.user_choice = e.comment_addr
                        else:
                            e.user_choice = 'skip'

                self._log(f'审核完成: {accept_calc} 项用计算值, '
                          f'{accept_cmt} 项用注释值, {accept_skip} 项跳过')

        # 检测模式：冲突审核完成后输出总结报告，跳过CSV生成
        if detect_mode:
            self._log('')
            self._log('=' * 60)
            self._log('  DataDefine.h 地址检测报告')
            self._log('=' * 60)
            self._log(f'  字段总数: {len(all_fields)}')
            self._log(f'  地址校验: {verified_cnt} 一致, {conflict_cnt} 冲突, {unverified_cnt} 无注释')
            if range_violations:
                self._log(f'  越界警告: {len(range_violations)} 处')
            for tag in ['GUR', 'GUW', 'GUS']:
                if tag in user_bodies:
                    cnt = sum(1 for fi in all_fields if fi.section == tag)
                    self._log(f'  [{tag}]: {cnt} 个字段')
            self._log('=' * 60)
            self._log('[检测完成]')
            self._set_progress(100, '检测完成')
            self._last_stats = {
                'fields': len(all_fields), 'verified': verified_cnt,
                'conflicts': conflict_cnt, 'unverified': unverified_cnt,
                'range': len(range_violations),
            }
            self._last_report_data = {
                'generated_at': time.strftime('%Y-%m-%d %H:%M:%S'),
                'mode': '仅检测',
                'project': proj,
                'header': hp,
                'field_count': len(all_fields),
                'verified': verified_cnt,
                'conflicts': conflict_cnt,
                'unverified': unverified_cnt,
                'review_items': collect_review_items(read_only=True),
                'range_violations': range_report_items,
                'csv_warnings': [],
                'details': {},
                'warnings': [],
                'stats': {},
            }
            return 'detected'

        # 生成CSV行
        gen_rows = core.generate_rows(entries)
        self._log(f'生成 {len(gen_rows)} 个CSV条目')

        # 读取模板
        self._set_progress(50, '[4/6] 读取模板...')
        self._log('读取模板CSV...')
        existing_rows, existing_order, _ = core.read_existing_csv(template)
        self._log(f'模板有 {len(existing_order)} 个条目')

        # 合并
        self._set_progress(65, '[5/6] 合并条目...')
        final_rows, stats, details, warnings = core.merge_with_template(existing_rows, existing_order, gen_rows)
        self._log(f'保留正确: {stats["kept"]} | 修正错误: {stats["corrected"]} | '
                  f'补充缺失: {stats["added"]} | 保留自定义: {stats["preserved"]}')
        self._log(f'最终条目数: {len(final_rows)}')
        stats['total'] = len(final_rows)
        stats['warnings'] = len(warnings)

        if self._cancelled():
            return 'cancelled'

        # 补充条目明细
        if details['added']:
            self._log(f'--- 补充条目明细 ({len(details["added"])} 项) ---')
            for d in details['added'][:100]:
                self._log(f'  + {d["vname"]:<12} 地址={d["addr"]:>5}  类型={d["vtype"]:<8} 通道={d["ch_name"]}')
            if len(details['added']) > 100:
                self._log(f'  ... 还有 {len(details["added"]) - 100} 项（已省略）')

        # 修正条目明细
        if details['corrected']:
            self._log(f'--- 修正条目明细 ({len(details["corrected"])} 项) ---')
            for d in details['corrected'][:80]:
                self._log(f'  ~ {d["vname"]:<14} 地址={d["addr"]:>5}  {d["changes"]}')
            if len(details['corrected']) > 80:
                self._log(f'  ... 还有 {len(details["corrected"]) - 80} 项（已省略）')

        # 警告信息
        if warnings:
            bf_warns = [w for w in warnings if w['type'] == 'bitfield_skip']
            tp_warns = [w for w in warnings if w['type'] == 'type_mismatch']
            if bf_warns:
                self._log(f'⚠ 位域冲突 ({len(bf_warns)} 处，已保留模板SINGLE，跳过位变量):', error=True)
                for w in bf_warns:
                    self._log(f'  {w["message"]}', error=True)
            if tp_warns:
                self._log(f'⚠ 通道类型不一致 ({len(tp_warns)} 处，已保留模板类型):', error=True)
                for w in tp_warns[:30]:
                    self._log(f'  [{w["vname"]}] {w["message"]}', error=True)
                if len(tp_warns) > 30:
                    self._log(f'  ... 还有 {len(tp_warns) - 30} 项', error=True)

        if self._cancelled():
            return 'cancelled'

        # 写入
        self._set_progress(85, '[6/6] 写入文件...')
        self._log('正在写入文件...')
        actual = core.write_csv_smart(final_rows, out_path, params['encoding'],
                                      template_path=params.get('template'))
        self._set_progress(100, '完成')
        self._log(f'[成功] 已导出 {len(final_rows)} 行 → {actual}', ok=True)
        self._last_output = actual
        self._last_stats = stats
        self._last_report_data = {
            'generated_at': time.strftime('%Y-%m-%d %H:%M:%S'),
            'mode': '生成地址表',
            'project': proj,
            'header': hp,
            'template': template,
            'output': actual,
            'field_count': len(all_fields),
            'verified': verified_cnt,
            'conflicts': conflict_cnt,
            'unverified': unverified_cnt,
            'review_items': collect_review_items(),
            'range_violations': range_report_items,
            'csv_warnings': list(csv_warnings),
            'details': details,
            'warnings': warnings,
            'stats': dict(stats),
            'generated_count': len(gen_rows),
            'template_count': len(existing_order),
            'auto_calc': bool(auto_calc),
            'backup_path': backup_path,
        }
        return 'success'

    def _run_done(self, outcome):
        self._running = False
        self.cancel_btn.pack_forget()
        self.progress.stop()
        self.progress.configure(mode='indeterminate')
        self.progress.pack_forget()
        if outcome == 'success' and self._last_stats:
            s = self._last_stats
            summary = (f'生成完成：保留 {s["kept"]} · 修正 {s["corrected"]} · '
                       f'新增 {s["added"]} · 模板独有 {s["preserved"]} · 共 {s["total"]} 条')
            self._show_result(summary, self._last_output)
            self.status_var.set(f'生成完成，警告 {s.get("warnings", 0)} 项')
            self.open_file_btn.focus_set()
        elif outcome == 'detected' and self._last_stats:
            s = self._last_stats
            summary = (f'检测完成：字段 {s["fields"]} · 一致 {s["verified"]} · '
                       f'冲突 {s["conflicts"]} · 无注释 {s["unverified"]}')
            self._show_result(summary, f'越界警告：{s["range"]} 处', allow_open=False)
            self.status_var.set('检测完成')
            self.export_report_btn.focus_set()
        elif outcome == 'cancelled':
            self.status_var.set('已取消，未生成文件')
            self._show_result('处理已取消：可调整设置后直接重试', '', allow_open=False)
            self.retry_btn.pack(side=tk.LEFT, padx=5)
            self.retry_btn.focus_set()
        else:
            self.status_var.set('处理失败，请查看详细日志')
            self._toggle_log(force_show=True)
            self._show_result('处理失败：请查看日志，修正后可直接重试', '', allow_open=False)
            self.retry_btn.pack(side=tk.LEFT, padx=5)
            self.retry_btn.focus_set()
        self._refresh_input_status()

    def _log(self, msg, error=False, ok=False):
        def _write():
            self.log.configure(state=tk.NORMAL)
            if error:
                self.log.insert(tk.END, f'[错误] {msg}\n', 'error')
            elif ok:
                self.log.insert(tk.END, f'{msg}\n', 'ok')
            else:
                self.log.insert(tk.END, f'{msg}\n')
            self.log.see(tk.END)
            self.log.configure(state=tk.DISABLED)

        if not self._closing:
            self.root.after(0, _write)

    def _clear_log(self):
        self.log.configure(state=tk.NORMAL)
        self.log.delete(1.0, tk.END)
        self.log.configure(state=tk.DISABLED)

    def _on_close(self):
        if self._running:
            close = messagebox.askyesno("任务正在运行", "确定关闭程序吗？当前任务将被取消。")
            if not close:
                return
            self._cancel_event.set()
        self._save_paths()
        self._closing = True
        self.root.destroy()

    def _open_output_dir(self):
        out = self._last_output or self.output_var.get().strip()
        if out:
            d = os.path.dirname(out)
            if os.path.isdir(d):
                os.startfile(d)
            else:
                messagebox.showinfo("提示", "输出目录不存在")
        elif self.template_var.get().strip():
            d = os.path.dirname(self.template_var.get().strip())
            if os.path.isdir(d):
                os.startfile(d)
        else:
            messagebox.showinfo("提示", "请先设置模板CSV或输出路径")

    def _open_program_dir(self):
        directory = (os.path.dirname(sys.executable) if getattr(sys, 'frozen', False)
                     else SCRIPT_DIR)
        try:
            os.startfile(directory)
        except OSError as e:
            messagebox.showerror('打开失败', f'无法打开程序目录：\n{e}')

    def _open_output_file(self):
        path = self._last_output
        if path and os.path.isfile(path):
            os.startfile(path)
        else:
            messagebox.showinfo("提示", "结果文件不存在，请重新生成。")

    def _export_processing_report(self):
        if not self._last_report_data:
            messagebox.showinfo('提示', '当前没有可导出的处理报告。')
            return

        output = self._last_report_data.get('output', '')
        if output:
            initial_dir = os.path.dirname(output)
            initial_name = os.path.splitext(os.path.basename(output))[0] + '_处理报告.txt'
        else:
            initial_dir = self._last_report_data.get('project', '')
            initial_name = f'地址检测报告_{time.strftime("%Y%m%d_%H%M%S")}.txt'

        path = filedialog.asksaveasfilename(
            title='导出完整处理报告',
            initialdir=initial_dir if os.path.isdir(initial_dir) else None,
            initialfile=initial_name,
            defaultextension='.txt',
            filetypes=[('文本文件', '*.txt'), ('所有文件', '*.*')],
        )
        if not path:
            return

        try:
            content = format_processing_report(self._last_report_data)
            with open(path, 'w', encoding='utf-8-sig', newline='') as report_file:
                report_file.write(content)
        except OSError as e:
            messagebox.showerror('导出失败', f'无法写入报告:\n{e}')
            return

        self._last_report_path = path
        self.open_report_btn.configure(state=tk.NORMAL)
        if not self.open_report_btn.winfo_ismapped():
            self.open_report_btn.pack(side=tk.LEFT, padx=5)
        self.status_var.set('完整处理报告已导出')
        if messagebox.askyesno('导出成功', f'报告已保存至:\n{path}\n\n是否立即打开？'):
            self._open_report()

    def _open_report(self):
        if self._last_report_path and os.path.isfile(self._last_report_path):
            try:
                os.startfile(self._last_report_path)
            except OSError as e:
                messagebox.showerror('打开失败', f'无法打开报告:\n{e}')
        else:
            self.open_report_btn.configure(state=tk.DISABLED)
            messagebox.showinfo('提示', '报告文件不存在，请重新导出。')

    def _copy_output_path(self):
        path = self._last_output or self.output_var.get().strip()
        if not path:
            messagebox.showinfo("提示", "当前没有可复制的结果路径。")
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(path)
        self.status_var.set('结果路径已复制')

    def _copy_log(self):
        content = self.log.get('1.0', 'end-1c')
        if not content:
            messagebox.showinfo('提示', '当前没有可复制的日志。')
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(content)
        self.status_var.set('详细日志已复制')


def main():
    root = TkinterDnD.Tk() if DND_AVAILABLE else tk.Tk()
    _enable_high_dpi(root)
    app = ModbusExportGUI(root)
    app.log.tag_configure('error', foreground='red')
    app.log.tag_configure('ok', foreground='green')
    root.mainloop()


if __name__ == '__main__':
    main()
