import asyncio
import secrets

from sqlalchemy import exists, func, select

from app.core.config import get_settings
from app.core.security import hash_password
from app.db import session_factory
from app.models import Account, DemoDevice, Patient, PatientGuardian, Role
from app.services.escort_service import add_demo_profile


async def main() -> None:
    if get_settings().app_env != "local":
        raise SystemExit("只在本地环境初始化演示数据。")
    password = secrets.token_urlsafe(15)
    hashed = await hash_password(password)
    patients = [Patient(name=name) for name in ("许明华", "程雨宁", "方述平")]
    companion_one = Account(
        name="刘晓芸", phone="13800000001", role=Role.COMPANION, password_hash=hashed
    )
    companion_two = Account(
        name="周明远", phone="13800000003", role=Role.COMPANION, password_hash=hashed
    )
    manager = Account(name="演示管理员", phone="13800000000", role=Role.ADMIN, password_hash=hashed)
    guardian = Account(name="许文婷", phone="13900000000", role=Role.GUARDIAN, password_hash=hashed)

    async with session_factory() as session, session.begin():
        await session.execute(select(func.pg_advisory_xact_lock(640157)))
        for model in (Account, Patient, DemoDevice):
            if await session.scalar(select(exists().select_from(model))):
                raise SystemExit("数据库已有演示数据，请沿用原设备编号和账号。")
        session.add_all([*patients, companion_one, companion_two, manager, guardian])
        await session.flush()

        devices = [DemoDevice(patient_id=patient.patient_id) for patient in patients]
        session.add_all(devices)
        session.add(
            PatientGuardian(
                patient_id=patients[0].patient_id,
                guardian_id=guardian.account_id,
                availability={"mon": ["am"], "wed": ["am", "pm"], "sat": ["am", "pm"]},
            )
        )
        await add_demo_profile(
            session,
            account_id=companion_one.account_id,
            service_focus="长者陪诊、复诊及检查路线协助",
        )
        await add_demo_profile(
            session, account_id=companion_two.account_id, service_focus="孕产陪同、异地就医流程协助"
        )
        await session.flush()
        device_ids = [device.device_id for device in devices]

    for case, device_id in zip(("长者及家属共享", "孕产陪诊", "异地就医"), device_ids, strict=True):
        print(f"预约端 · {case}：{device_id}")
    print("陪诊工作台：13800000001、13800000003　管理员：13800000000")
    print("家属端：13900000000　已绑定长者案例")
    print(f"本地演示账号密码：{password}")


if __name__ == "__main__":
    asyncio.run(main())
