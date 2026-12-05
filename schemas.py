# -*- coding: utf-8 -*-
"""6 个工具的 LLM 可见契约（唯一正式 schema 来源）。

description 与 input_schema 由 agentscope 推断后固化；docstring / Args
只是代码注释，不做双向锚定。改契约只改本文件，然后跑
`python show_tool_schema.py` 刷新 tools_schema.json 快照。
"""

_TOOL_SCHEMAS = {'process_tools_exec': {'description': '启动一条 shell 命令作为托管进程运行。background=False '
                                       '前台等待结束后返回净化输出（超时不杀进程，自动转入后台继续运行）；background=True 立即返回进程编号，进程后台持续运行。detach=True '
                                       '启动不受托管的 OS 进程（只回 PID，托管能力全部失效）；no_shell=True 时 command 传 argv '
                                       '列表原生直启。',
                        'input_schema': {'properties': {'command': {'anyOf': [{'type': 'string'},
                                                                              {'items': {}, 'type': 'array'}],
                                                                    'description': '要执行的 shell 命令字符串（语法随 '
                                                                                   'shell '
                                                                                   '参数，跨平台自行负责）；no_shell=True '
                                                                                   '时改传 argv 列表（如 ["python", '
                                                                                   '"-c", "print(1)"]，或其 '
                                                                                   'JSON 数组字符串）。'},
                                                        'background': {'default': False,
                                                                       'description': '是否后台运行。False=前台等待结束再返回（默认），True=启动后立即返回进程编号。',
                                                                       'type': 'boolean'},
                                                        'timeout': {'default': 60,
                                                                    'description': '前台模式等待秒数，超时不杀进程，自动转入后台继续运行，'
                                                                                   '返回超时前输出末尾倒数 20 行（success 语义）。0 '
                                                                                   '或负数表示永不超时一直等。后台模式忽略此参数。',
                                                                    'type': 'integer'},
                                                        'cwd': {'default': '',
                                                                'description': '工作目录，相对路径相对于第一个项目目录（未配置项目目录时相对于 '
                                                                               'workspace）。空串表示使用项目目录（未配置时 '
                                                                               'workspace）。',
                                                                'type': 'string'},
                                                        'max_output_chars': {'default': 4096,
                                                                             'description': '前台模式返回输出的字符上限，超出则截断并提示完整日志路径，上限 '
                                                                                            '16384。',
                                                                             'type': 'integer'},
                                                        'name': {'default': '',
                                                                 'description': '给人看的进程标签（≤80 字符），出现在 '
                                                                                'exec/check/list '
                                                                                '与通知里，多进程并跑时方便认亲；纯展示不影响执行。',
                                                                 'type': 'string'},
                                                        'env': {'additionalProperties': True,
                                                                'default': {},
                                                                'description': '增量环境变量，传 JSON 字典（如 '
                                                                               '{"PYTHONUNBUFFERED": '
                                                                               '"1"}），在宿主环境之上叠加、只对本进程生效。',
                                                                'type': 'object'},
                                                        'hide_window': {'default': False,
                                                                        'description': 'Windows '
                                                                                       '下隐藏子进程的控制台窗口（CREATE_NO_WINDOW），跑不该弹窗的脚本时用；POSIX '
                                                                                       '忽略，与 detach=True '
                                                                                       '无叠加意义。',
                                                                        'type': 'boolean'},
                                                        'detach': {'default': False,
                                                                   'description': 'True '
                                                                                  '时启动完全不受本插件控制的脱离进程：立即返回 OS '
                                                                                  '级 PID（不是 #N 编号），无 '
                                                                                  'stdin/stdout/stderr '
                                                                                  '管道（输出丢弃，需要就自己在 command '
                                                                                  '里重定向）、无超时、不进注册表（list/check/communicate/notice '
                                                                                  '都看不到它）、宿主退出不被清理、不占名额。之后管理需用系统命令按 '
                                                                                  'PID 自理（Windows taskkill '
                                                                                  '/F /T /PID、POSIX kill；注意 '
                                                                                  'PID 是 shell 进程，杀整树要 '
                                                                                  '/T）。background/timeout/max_output_chars/encoding '
                                                                                  '参数失效。',
                                                                   'type': 'boolean'},
                                                        'encoding': {'default': 'auto',
                                                                     'description': '管道编解码 codec（输出解码与 stdin '
                                                                                    '编码共用）。auto（默认）=本机原生编码（Windows '
                                                                                    '取控制台码页，中文系统即 '
                                                                                    'GBK，返回信息会写明实际值）；输出乱码或 '
                                                                                    'stdin 中文失配时显式指定（如 utf-8 '
                                                                                    '/ gbk / cp437），未知 codec '
                                                                                    '会报错。',
                                                                     'type': 'string'},
                                                        'patch_win_py_utf8': {'default': False,
                                                                              'description': '仅在 Windows '
                                                                                             '有效，其他系统忽略。跑 '
                                                                                             'Python '
                                                                                             '程序时推荐启用：向子进程注入 '
                                                                                             'PYTHONUTF8=1、把 '
                                                                                             'PowerShell 控制台 '
                                                                                             'IO 编码钉成 '
                                                                                             'UTF-8，并强制按 '
                                                                                             'utf-8 解码（为 '
                                                                                             'true 时忽略 '
                                                                                             'encoding '
                                                                                             '参数，返回信息会注明）。',
                                                                              'type': 'boolean'},
                                                        'no_shell': {'default': False,
                                                                     'description': 'True=不经 shell '
                                                                                    '的原生直启（create_subprocess_exec），command '
                                                                                    '必须传 argv '
                                                                                    '列表；无重定向/管道/&&/通配符等 '
                                                                                    'shell 语义（想要就得自己套一层 '
                                                                                    'shell '
                                                                                    '命令），换来零引号地狱与元字符误伤。注意直启目标本身就是 '
                                                                                    'cmd/sh '
                                                                                    '类解释器时，它会再解析自己的命令行，元字符免疫只对 '
                                                                                    'argv 传参的真程序（python/git '
                                                                                    '等）有效。',
                                                                     'type': 'boolean'},
                                                        'shell': {'default': 'auto',
                                                                  'description': '命令解释器：auto（默认——Windows '
                                                                                 'pwsh > powershell > '
                                                                                 'cmd、Linux bash > sh、macOS '
                                                                                 'zsh > bash > '
                                                                                 'sh，按可用性自动回落；旧值 default 等同 '
                                                                                 'auto）/ pwsh（PowerShell '
                                                                                 '语法，Windows PowerShell 5.1 '
                                                                                 '兜底）/ bash / cmd（Windows 原生 '
                                                                                 'cmd.exe /c，仅 Windows：cmd '
                                                                                 '内建命令与 %VAR% '
                                                                                 '展开原样可用，引号路径直接写、不需要 & '
                                                                                 '调用符）。显式选定的 shell '
                                                                                 '不适用或找不到时报错引导，不静默换壳。no_shell=True '
                                                                                 '时忽略。PowerShell 下以引号开头的 exe '
                                                                                 '路径会自动补 `&` 调用运算符，$var 是 PS '
                                                                                 '插值语法。',
                                                                  'type': 'string'}},
                                         'required': ['command'],
                                         'type': 'object',
                                         'additionalProperties': False}},
 'process_tools_list': {'description': '列出当前会话的托管进程，每行：编号、状态、退出码、运行时长、命令摘要。\n已注册通知的运行中进程带 🔔 标记。',
                        'input_schema': {'properties': {'limit': {'default': 10,
                                                                  'description': '最多列出的进程数，默认 10（新进程在前）；≤0 = '
                                                                                 '全部列出。',
                                                                  'type': 'integer'}},
                                         'type': 'object',
                                         'additionalProperties': False}},
 'process_tools_check': {'description': '查看某个托管进程的当前状态：状态、退出码、已运行时长、命令、日志路径，以及输出日志末尾若干行。已结束进程同样可查。',
                         'input_schema': {'properties': {'process_id': {'description': '进程编号 #N（exec '
                                                                                       '返回的编号，支持 1、"1"、"#1" '
                                                                                       '三种写法）。'},
                                                         'tail_lines': {'default': 20,
                                                                        'description': '返回输出日志的末尾行数，默认 20，最大 '
                                                                                       '200；0 表示不看输出只看状态。',
                                                                        'type': 'integer'}},
                                          'required': ['process_id'],
                                          'type': 'object',
                                          'additionalProperties': False}},
 'process_tools_wait': {'description': '前台等待一个或一批后台进程结束（all 语义：全部结束才返回）。超时只报「仍运行中」，绝不杀进程。已结束进程立即返回终态。',
                        'input_schema': {'properties': {'process_id': {'description': '进程编号：单个（1 / "1" / '
                                                                                      '"#1"）或编号列表（如 [1, '
                                                                                      '2]），列表时全部结束才返回（all '
                                                                                      '语义）。'},
                                                        'timeout': {'default': 60,
                                                                    'description': '总等待预算秒数（对整批共享），0 '
                                                                                   '或负数表示一直等到全部结束。超时返回「仍运行中」，进程不受影响，可再次 '
                                                                                   'wait 或挂 '
                                                                                   'process_tools_notice '
                                                                                   '等异步通知。',
                                                                    'type': 'integer'},
                                                        'tail_lines': {'default': 20,
                                                                       'description': '每个进程返回的日志尾部行数，默认 '
                                                                                      '20，最大 200；0 = 只回状态行。',
                                                                       'type': 'integer'}},
                                         'required': ['process_id'],
                                         'type': 'object',
                                         'additionalProperties': False}},
 'process_tools_communicate': {'description': '与托管进程交互。action '
                                              '四选一：write_stdin=写标准输入（应答提示/送代码）；read_stdout=读输出缓冲（增量续读）；send_sigint=发送中断（Windows '
                                              '送 CTRL_BREAK，对 shell 包装的命令常无效，以返回里的「实测」行为准；要确定终止用 '
                                              'send_sigkill）；send_sigkill=强杀进程及子孙。',
                               'input_schema': {'properties': {'process_id': {'description': '进程编号 #N（支持 '
                                                                                             '1、"1"、"#1" '
                                                                                             '三种写法）。'},
                                                               'action': {'description': '操作类型，write_stdin / '
                                                                                         'read_stdout / '
                                                                                         'send_sigint / '
                                                                                         'send_sigkill 四选一。',
                                                                          'type': 'string'},
                                                               'text': {'default': '',
                                                                        'description': 'write_stdin '
                                                                                       '时要写入的文本；其他 action '
                                                                                       '忽略。',
                                                                        'type': 'string'},
                                                               'append_newline': {'default': True,
                                                                                  'description': 'write_stdin '
                                                                                                 '时自动在文本末尾补换行符（模拟回车提交），text '
                                                                                                 '已以换行结尾则不重复补。',
                                                                                  'type': 'boolean'},
                                                               'read_offset': {'default': 0,
                                                                               'description': 'read_stdout '
                                                                                              '的起始偏移，传上次返回的『下一偏移』增量续读，0 '
                                                                                              '表示从缓冲现存最旧处开始。注意按原始字节切片：边界可能落在半行/半个多字节字符上，边界处可能出现残行或替换符，完整准确内容以日志文件（check '
                                                                                              '返回路径）为准。',
                                                                               'type': 'integer'},
                                                               'max_bytes': {'default': 8192,
                                                                             'description': 'read_stdout '
                                                                                            '单次最多返回的字节数，默认 '
                                                                                            '8192，上限 65536。',
                                                                             'type': 'integer'},
                                                               'group': {'default': False,
                                                                         'description': 'send_sigint '
                                                                                        '时是否对整进程组发信号（True=连子进程一起中断，False=只中断主进程）。Windows '
                                                                                        '下 sigint 走 '
                                                                                        'CTRL_BREAK，总是整组生效，此参数无差别。send_sigkill '
                                                                                        '本来就杀整棵树，忽略此参数。',
                                                                         'type': 'boolean'}},
                                                'required': ['process_id', 'action'],
                                                'type': 'object',
                                                'additionalProperties': False}},
 'process_tools_notice': {'description': '注册后台进程的完成/周期通知（进程结束推送状态并唤醒处理）；cancel=True 取消注册并撤回尚未投出的通知。\n'
                                         '⚠️ 通知只在会话空闲（你停止调用工具、回合结束）时投出：连续调工具期间挂起不出现、停手后补发。\n'
                                         '仅运行中进程可注册，已结束→报错并引导 process_tools_check。',
                          'input_schema': {'properties': {'process_id': {'description': '进程编号：单个（1 / "1" / '
                                                                                        '"#1"）或编号列表（如 [1, '
                                                                                        '2]），逐个独立校验，任一无效不影响其他编号。'},
                                                          'interval_seconds': {'default': 0,
                                                                               'description': '周期通知间隔秒数。0（默认）=仅完成通知；1~29 '
                                                                                              '非法；≥30 '
                                                                                              '生效（整批共享，长任务推荐 '
                                                                                              '≥900）。cancel=True '
                                                                                              '时忽略。',
                                                                               'type': 'integer'},
                                                          'cancel': {'default': False,
                                                                     'description': 'True=取消模式（默认 '
                                                                                    'False=注册/更新通知）。',
                                                                     'type': 'boolean'}},
                                           'required': ['process_id'],
                                           'type': 'object',
                                           'additionalProperties': False}}}
