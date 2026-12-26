"""インストール計画（同梱サービスの一覧・手順・サービス用のユーザー）の組み立てと表示。"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path

from argos.install.system_commands import ServiceAccount, lookup_uid
from argos.value_types.json_types import JsonObject, JsonValue

# src/argos/install/plan.py から3つ上がリポジトリの最上位。
DEFAULT_MANIFEST = Path(__file__).resolve().parents[3] / "installer" / "services.json"


DEFAULT_OS_PACKAGES = (
    "alsa-utils",
    "build-essential",
    "chromium-browser|chromium",
    "cron",
    "curl",
    "ffmpeg",
    "fonts-ipafont-gothic",
    "fonts-ipafont-mincho",
    "git",
    "liblgpio-dev",
    "openssl",
    "python3-dev",
    "swig",
    "tmux",
    "x11-xserver-utils",
)


KIOSK_OS_PACKAGES = ("xserver-xorg", "lightdm", "openbox")


@dataclass(frozen=True)
class BundledService:
    """ARGOS一式で扱うサービス定義。"""

    name: str
    description: str
    kind: str
    bundle: str
    source: str = ""
    unit: str = ""
    current_path: str = ""
    endpoint: str = ""
    enabled_by_default: bool = False


@dataclass(frozen=True)
class InstallStep:
    """インストーラが実行する1手順。"""

    action: str
    target: str
    detail: str
    service: str = ""


@dataclass(frozen=True)
class InstallPlan:
    """ARGOSインストール計画。"""

    project_dir: str
    system_unit_dir: str
    user_unit_dir: str
    service_user: str
    service_group: str
    service_home: str
    service_uid: str
    bootstrap: bool
    os_packages: list[str]
    steps: list[InstallStep]
    services: list[BundledService]

    @property
    def account(self) -> ServiceAccount:
        """サービスを動かすユーザー。"""
        return ServiceAccount(self.service_user, self.service_group, self.service_home, self.service_uid)


def load_manifest(path: Path = DEFAULT_MANIFEST) -> list[BundledService]:
    """サービスマニフェストを読み込む。"""
    with path.open(encoding="utf-8") as fp:
        data = json.load(fp)
    services = data.get("services", [])
    if not isinstance(services, list):
        raise ValueError("services は配列で指定してください")
    if not all(isinstance(item, dict) for item in services):
        raise ValueError("services の要素はサービス定義のオブジェクトで指定してください")
    return [service_from_dict(item) for item in services]


def service_from_dict(item: JsonObject) -> BundledService:
    """辞書からサービス定義を作る。"""
    required = ("name", "description", "kind", "bundle")
    missing = [key for key in required if not item.get(key)]
    if missing:
        raise ValueError(f"サービス定義に必須項目がありません: {', '.join(missing)}")
    return BundledService(
        name=str(item["name"]),
        description=str(item["description"]),
        kind=str(item["kind"]),
        bundle=str(item["bundle"]),
        source=str(item.get("source", "")),
        unit=str(item.get("unit", "")),
        current_path=str(item.get("current_path", "")),
        endpoint=str(item.get("endpoint", "")),
        enabled_by_default=bool(item.get("enabled_by_default", False)),
    )


@dataclass(frozen=True)
class InstallLocations:
    """インストール先。ARGOS のフォルダと、system・user の systemd のユニットを置く場所。"""

    project_dir: Path
    system_unit_dir: Path
    user_unit_dir: Path


def service_account(user: str, group: str = "", home: Path | None = None) -> ServiceAccount:
    """サービス用のユーザーを決める。グループは未指定ならユーザーと同じ名前、ホームは /home/ユーザー名。"""
    return ServiceAccount(user, group or user, str(home or Path("/home") / user), lookup_uid(user))


def build_install_plan(
    services: list[BundledService],
    locations: InstallLocations,
    account: ServiceAccount,
    *,
    bootstrap: bool = False,
    os_packages: list[str] | None = None,
) -> InstallPlan:
    """サービス定義からインストール計画を作る。"""
    project_dir = locations.project_dir
    service_user = account.user
    packages = list(os_packages or DEFAULT_OS_PACKAGES)
    has_kiosk = any(service.name == "argos-dashboard-kiosk" for service in services)
    if bootstrap and os_packages is None and has_kiosk:
        packages.extend(package for package in KIOSK_OS_PACKAGES if package not in packages)
    steps: list[InstallStep] = [
        InstallStep("check", str(project_dir), "ARGOS本体の作業ディレクトリを確認する"),
        InstallStep("sync", str(project_dir), "uv sync --extra faceでARGOS本体の仮想環境を作成する"),
        InstallStep("config", str(project_dir / "config.yaml"), "ARGOS本体とRunnerの共通設定を準備する"),
    ]
    if bootstrap:
        steps = [
            InstallStep("user", service_user, "ARGOS専用ユーザーを作成する"),
            InstallStep("group", service_user, "audio/video/input/render/gpio/i2c/spiグループへ追加する"),
            InstallStep("apt", " ".join(packages), "ARGOS実行に必要なOSパッケージを導入する"),
            InstallStep("uv", service_user, "ARGOS実行ユーザーの~/.local/binへuvを導入する"),
            InstallStep("linger", service_user, "user systemdを起動時から使えるようにする"),
            InstallStep("chown", str(project_dir), "ARGOSプロジェクトを専用ユーザー所有にする"),
            *steps,
        ]
    if has_kiosk:
        steps.append(InstallStep("policy", "chromium", "Chromium kiosk向け管理ポリシーを配置する"))
    if any(service.kind == "user" for service in services):
        steps.append(InstallStep("home", service_user, "user serviceが使うホーム内設定ディレクトリの所有者を補正する"))
    for service in services:
        steps.extend(service_steps(service, locations))
    return InstallPlan(
        project_dir=str(project_dir),
        system_unit_dir=str(locations.system_unit_dir),
        user_unit_dir=str(locations.user_unit_dir),
        service_user=account.user,
        service_group=account.group,
        service_home=account.home,
        service_uid=account.uid,
        bootstrap=bootstrap,
        os_packages=packages,
        steps=steps,
        services=services,
    )


def service_steps(service: BundledService, locations: InstallLocations) -> list[InstallStep]:
    """サービスごとのインストール手順を作る。"""
    project_dir = locations.project_dir
    if service.kind == "external":
        return [
            InstallStep(
                "configure",
                service.endpoint,
                "外部サービスとして接続先をconfig.yamlへ設定する",
                service=service.name,
            )
        ]
    steps: list[InstallStep] = []
    if service.source and service.source != "." and service.kind not in ("data", "external"):
        source_path = project_dir / service.source
        steps.append(InstallStep("sync", str(source_path), "サブプロジェクトをuv syncする", service=service.name))
    elif service.source and service.source != "." and service.kind == "data":
        steps.append(InstallStep("check", str(project_dir / service.source), "データディレクトリの存在を確認する", service=service.name))
    if service.unit:
        unit_dir = locations.user_unit_dir if service.kind == "user" else locations.system_unit_dir
        unit_target = unit_dir / Path(service.unit).name
        steps.append(InstallStep("render-unit", str(unit_target), "systemd unitをテンプレートから生成する", service=service.name))
        if service.enabled_by_default:
            steps.append(InstallStep("enable", service.name, "systemd enableを行う", service=service.name))
    if service.name == "agent-limit":
        steps.append(InstallStep("cron", service.name, "update_limits.pyをcronへ重複なしで登録する", service=service.name))
    return steps


def plan_to_dict(plan: InstallPlan) -> JsonObject:
    """インストール計画をJSON化しやすい辞書へ変換する。"""
    os_packages: list[JsonValue] = [*plan.os_packages]
    services: list[JsonValue] = [asdict(service) for service in plan.services]
    steps: list[JsonValue] = [asdict(step) for step in plan.steps]
    return {
        "project_dir": plan.project_dir,
        "system_unit_dir": plan.system_unit_dir,
        "user_unit_dir": plan.user_unit_dir,
        "service_user": plan.service_user,
        "service_group": plan.service_group,
        "service_home": plan.service_home,
        "service_uid": plan.service_uid,
        "bootstrap": plan.bootstrap,
        "os_packages": os_packages,
        "services": services,
        "steps": steps,
    }


def format_plan(plan: InstallPlan) -> str:
    """人が読むためのインストール計画テキストを作る。"""
    lines = [
        "ARGOSインストール計画",
        f"- project_dir: {plan.project_dir}",
        f"- system_unit_dir: {plan.system_unit_dir}",
        f"- user_unit_dir: {plan.user_unit_dir}",
        f"- service_user: {plan.service_user}",
        f"- service_group: {plan.service_group}",
        f"- service_home: {plan.service_home}",
        f"- service_uid: {plan.service_uid or '(未作成)'}",
        f"- bootstrap: {'有効' if plan.bootstrap else '無効'}",
        "",
        "対象サービス:",
    ]
    for service in plan.services:
        enabled = "既定ON" if service.enabled_by_default else "任意"
        lines.append(f"- {service.name}: {service.bundle}/{service.kind} {enabled} - {service.description}")
    lines.append("")
    lines.append("手順:")
    for index, step in enumerate(plan.steps, 1):
        prefix = f"{index}. {step.action}: {step.target}"
        if step.service:
            prefix += f" ({step.service})"
        lines.append(f"{prefix} - {step.detail}")
    return "\n".join(lines)


def refresh_plan_uid(plan: InstallPlan) -> InstallPlan:
    """bootstrap後にservice_uidを再解決した計画へ更新する。"""
    return InstallPlan(
        project_dir=plan.project_dir,
        system_unit_dir=plan.system_unit_dir,
        user_unit_dir=plan.user_unit_dir,
        service_user=plan.service_user,
        service_group=plan.service_group,
        service_home=plan.service_home,
        service_uid=lookup_uid(plan.service_user),
        bootstrap=plan.bootstrap,
        os_packages=plan.os_packages,
        steps=plan.steps,
        services=plan.services,
    )
