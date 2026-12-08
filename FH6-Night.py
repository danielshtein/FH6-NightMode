#!/usr/bin/env python3
"""Reversible night lighting preset for Horizon Solo on Windows."""

import argparse
import hashlib
import os
from pathlib import Path
import struct
import tempfile


SETTINGS = Path("TimeOfDay", "TimeOfDay_Brio.ppr")
STOCK_SHA256 = "2ca36676ef4a226e299887dc8815e2d47f2492a76f0da87c78e3fb3f87d8a91b"
PRESET_SHA256 = "d5f7a72ebdf43a72e9b599e047cbb03d87e7918c4b425abf3e46a4faa54f6680"
PREVIOUS_PRESET_SHA256 = "fc0df9e886537a6fa6993eed0162542a73e13428c64de3ff17e17f592fb755fe"
SEASONS = ("Spring", "Summer", "Autumn", "Winter")
SKY_VARIANTS = ("01", "02")
SELECTION_PROPERTIES = {"AvailableScenarios", "AvailableForRandomSelection", "DebugOnly"}
TEXTURE_TIMING = {"Time.StartTextureIndex", "Time.EndTextureIndex", "Time.FrameSkip"}
LIGHTS_ALWAYS_ON = struct.pack("<IBI4f", 1, 0, 2, 0, 1, 1, 1)


def read_lighting_groups(data):
    offset = 0

    def unpack(fmt):
        nonlocal offset
        layout = struct.Struct("<" + fmt)
        values = layout.unpack_from(data, offset)
        offset += layout.size
        return values

    version, name_count = unpack("II")
    if version != 3:
        raise ValueError(f"Неподдерживаемый формат PPR: {version}")
    names = []
    for _ in range(name_count):
        length, = unpack("B")
        name, = unpack(f"{length}s")
        names.append(name.decode("ascii"))

    _, group_count = unpack("HI")
    groups = {}
    for _ in range(group_count):
        kind, _, _, label, leaf_count = unpack("HffHI")
        is_lighting_group = names[kind] in {"Sky", "SkyZoneBinding"}
        properties = {}
        for _ in range(leaf_count):
            tag, name, _ = unpack("BHH")
            start = offset
            if tag in (5, 6):
                component_count, = unpack("I")
                for _ in range(component_count):
                    flag, key_count = unpack("BI")
                    if flag not in (0, 1) or (tag == 6 and flag != 0):
                        raise ValueError("Неподдерживаемый формат кривой PPR.")
                    key_width = 6 if flag else {5: 2, 6: 5}[tag]
                    offset += key_count * key_width * 4
            else:
                offset += {0: 4, 1: 4, 2: 4, 3: 2, 4: 8, 7: 16}[tag]
            if is_lighting_group:
                properties[names[name]] = (tag, start, offset)
        if is_lighting_group:
            groups[names[label]] = properties
    if offset != len(data):
        raise ValueError("Размер настроек PPR не совпал с описанием.")
    return groups


def night_lighting(baseline):
    groups = read_lighting_groups(baseline)
    replacements = []
    for season in SEASONS:
        for variant in SKY_VARIANTS:
            day = groups[f"Forte_{season}_{variant}"]
            night = groups[f"Forte_Night_{variant}_{season}"]
            if day.keys() != night.keys():
                raise ValueError("Дневной и ночной профили имеют разные свойства.")
            for name, (tag, start, end) in day.items():
                if name in SELECTION_PROPERTIES or (name.startswith("Time.") and name not in TEXTURE_TIMING):
                    continue
                night_tag, night_start, night_end = night[name]
                if tag != night_tag:
                    raise ValueError(f"Несовместимый тип свойства: {name}")
                payload = baseline[night_start:night_end]
                if name == "ForwardPlus.ForceForwardPlusOn":
                    payload = LIGHTS_ALWAYS_ON
                if payload != baseline[start:end]:
                    replacements.append((start, end, payload))

            day_city = groups[f"SkyZoneBinding_City_{season}_{variant}"]
            night_city = groups[f"SkyZoneBinding_City_Night_{variant}_{season}"]
            for name in ("TriggerID", "ZoneName"):
                tag, start, end = day_city[name]
                night_tag, night_start, night_end = night_city[name]
                if tag != night_tag or tag != 3:
                    raise ValueError(f"Несовместимый тип привязки освещения: {name}")
                replacements.append((start, end, baseline[night_start:night_end]))

    output = bytearray()
    position = 0
    for start, end, payload in sorted(replacements):
        output.extend(baseline[position:start])
        output.extend(payload)
        position = end
    output.extend(baseline[position:])
    return bytes(output)


def build_preset(stock):
    baseline = stock.read_bytes()
    if hashlib.sha256(baseline).hexdigest() != STOCK_SHA256:
        raise ValueError("Исходный файл отличается от проверенной версии 6.498.592.0.")

    preset = night_lighting(baseline)
    if hashlib.sha256(preset).hexdigest() != PRESET_SHA256:
        raise ValueError("Сгенерированный файл не прошёл контрольную проверку.")
    return preset


def main():
    parser = argparse.ArgumentParser(description="Экспериментальный ночной пресет для Horizon Solo.")
    parser.add_argument("action", choices=("on", "off", "status"))
    parser.add_argument("--game", type=Path, required=True, help="Папка с forzahorizon6.exe")
    args = parser.parse_args()
    stock = args.game / "media" / SETTINGS
    override = args.game / "mediapc" / SETTINGS

    try:
        if not stock.is_file():
            raise ValueError(f"Файл игры не найден: {stock}")
        old_preset = False
        if override.exists():
            installed_hash = hashlib.sha256(override.read_bytes()).hexdigest()
            old_preset = installed_hash == PREVIOUS_PRESET_SHA256
            if not old_preset and installed_hash != PRESET_SHA256:
                raise ValueError(f"Уже есть другой файл настроек: {override}")
            if args.action == "off":
                override.unlink()
                print("Пресет снят. Обычное освещение вернётся при следующем запуске.")
                return
            if not old_preset:
                print("Ночной пресет установлен.")
                return
            if args.action == "status":
                print("Установлен предыдущий ночной пресет. Команда on обновит его.")
                return
        if args.action != "on":
            print("Ночной пресет снят.")
            return

        preset = build_preset(stock)
        override.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=override.parent, delete=False) as pending:
            temporary_path = Path(pending.name)
            try:
                pending.write(preset)
                pending.close()
                if old_preset:
                    if hashlib.sha256(override.read_bytes()).hexdigest() != PREVIOUS_PRESET_SHA256:
                        raise ValueError("Файл пресета изменился во время обновления.")
                    os.replace(temporary_path, override)
                else:
                    # On Windows, rename fails if the destination appeared in the meantime.
                    os.rename(temporary_path, override)
            finally:
                pending.close()
                temporary_path.unlink(missing_ok=True)
        print("Ночной пресет установлен. Запусти игру заново и выбери Horizon Solo.")
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
