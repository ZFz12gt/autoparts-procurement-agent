# ADR 0007 · 沙箱绑自定义 seccomp 允许表

- 状态：已采纳
- 背景需求：沙箱只跑「算账」这类纯计算代码，Docker 自带的安全档是给通用容器设计的

## 决定

在 `--cap-drop ALL --no-new-privileges` 之外，再绑 `backend/config/sandbox-seccomp.json`：
以 Docker 官方默认档为基底，把 24 个「代码沙箱用不到」的系统调用从允许表里摘掉
（`ptrace`、`process_vm_readv/writev`、`bpf`、`perf_event_open`、`userfaultfd`、
`keyctl/add_key/request_key`、`mount/umount2/pivot_root/chroot`、`setns/unshare`、
`init_module/finit_module/delete_module`、`swapon/swapoff`、`open_by_handle_at` 等）。

配置：`SANDBOX_SECCOMP`（默认开）、`SANDBOX_SECCOMP_PROFILE`（不给就用随仓库那份）。
档案缺失时静默退回 Docker 默认档，而不是让沙箱起不来。

## 为什么以默认档为基底，而不是自己写一份允许表

自己从零写允许表，等于赌「我列全了 Python 需要的东西」。赌输的表现不是报错，
而是**沙箱永远启动失败**（`python` 连解释器都起不来），而且只在某些机器上失败。
默认档是 Docker 维护的、覆盖面经过验证的允许表，在它上面做减法风险小一个数量级。

## 踩到的坑：加 deny 组不生效

第一版是在 `syscalls` 最前面插一个 `SCMP_ACT_ERRNO` 组。跑真机：`ptrace` 照样通过。
原因不是顺序——是这份档案的 `defaultAction` 本身就是 `SCMP_ACT_ERRNO`，
**与默认动作同动作的规则会被当成空操作丢掉**。
正确做法是从允许表里把这些名字删掉，让它们自然落到默认动作上。
（用 `defaultAction: SCMP_ACT_ALLOW` 的档案加 deny 组是有效的，这也是我一开始被误导的地方。）

## 代价

- 允许表跟着 Docker 走，升级 Docker 大版本时需要重新生成一次（脚本见本 ADR 的提交说明）；
- 多一个部署文件要跟着镜像走（`Dockerfile` 里 `COPY config ./config`），漏了会静默退回默认档；
- 用户如果真需要 `ptrace`（比如调试器场景），得自己改档案——这正是不该默认放开的东西。
