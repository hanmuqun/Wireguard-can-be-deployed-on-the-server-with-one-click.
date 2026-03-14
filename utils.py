# utils.py
def parse_configs(text):
    configs = {}
    user = None
    lines = []
    in_config = False

    # 更鲁棒的匹配：忽略空行、只看严格的 BEGIN/END
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("-----BEGIN CONFIG "):
            if user:  # 防止上一个没结束
                configs[user] = "\n".join(lines).strip()
            in_config = True
            user = stripped.split("-----BEGIN CONFIG ")[1].split("-----")[0].strip()
            lines = []
            continue  # 跳过 BEGIN 行本身
        if stripped.startswith("-----END CONFIG "):
            if user and in_config:
                configs[user] = "\n".join(lines).strip()
                user = None
                in_config = False
            continue  # 跳过 END 行
        if in_config:
            lines.append(line)  # 保留原始行，包括缩进

    # 如果最后一个没结束，也保存
    if user and in_config:
        configs[user] = "\n".join(lines).strip()

    return configs

def update_progress(chunk, progress_bar, root):
    if "Progress: " in chunk:
        try:
            val = int(chunk.split("Progress: ")[1].split(" -")[0])
            progress_bar['value'] = val
            root.update_idletasks()
        except:
            pass