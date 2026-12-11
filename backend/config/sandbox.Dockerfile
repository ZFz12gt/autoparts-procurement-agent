# 沙箱镜像：run_python / run_skill / 图表出图共用同一个。
#
# 为什么要有这个文件：容器根文件系统是只读的，且没有开网，所以**运行时装不了包**。
# 需要 matplotlib 这类依赖的能力，只能把它烤进镜像层。
#
#   docker build -f config/sandbox.Dockerfile -t autoparts-sandbox:latest .
#   SANDBOX_IMAGE=autoparts-sandbox:latest
#
# 不建这个镜像也能用：run_python 只需要标准库；只有 render_chart(format="png")
# 和声明了 artifacts 的技能会报「镜像里没有 matplotlib」，并附上这条构建命令。
FROM python:3.13-slim

# 中文字体。没有它，图里的「已审核」「元」全是方块——比不出图更糟：
# 看着像渲染成功了，实际用户什么也读不出来。代价约 60MB。
RUN apt-get update \
    && apt-get install -y --no-install-recommends fonts-noto-cjk \
    && rm -rf /var/lib/apt/lists/*

# 只装纯 Python 轮子能装的最小集合。不装 pandas：
# 它会让镜像大 300MB，而采购场景的聚合在 ERP 侧已经算完了，进来只需画图。
RUN pip install --no-cache-dir "matplotlib==3.10.1" "numpy==2.2.4"

# matplotlib 要一个可写的配置目录来缓存字体表，而根文件系统是只读的。
# 指向 /tmp（容器内 16MB tmpfs，每次启动都是空的）：代价是每次重新扫字体。
ENV MPLCONFIGDIR=/tmp/matplotlib
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

WORKDIR /work
