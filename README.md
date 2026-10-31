# Bot de actividades para Albion Online

Bot de Discord modular para gestionar actividades del gremio con cupos por rol. Incluye asistencia, resultados, botín, ubicaciones, movimientos de almacenamiento y auditoría. Los datos se ingresan manualmente; no hay integración automática con Albion Online.

## Requisitos

- Python 3.11 o posterior.
- Un bot creado en Discord Developer Portal e invitado al servidor con permiso para usar comandos slash, enviar mensajes y ver canales.
- Activar **Server Members Intent** no es necesario para los comandos actuales. Tampoco se utiliza el intent de contenido de mensajes.

## Instalación en Windows PowerShell

Desde la carpeta del proyecto:

```powershell
.\venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
$env:DISCORD_TOKEN = "TU_TOKEN_DEL_BOT"
alembic upgrade head
python main.py
```

El bot también permite leer `TOKEN` desde `bot_config.py` para compatibilidad con el archivo local existente. Ese archivo está excluido de Git; no compartas ni publiques el token. Si el token estuvo expuesto, revócalo desde Discord Developer Portal.

SQLite se usa por defecto y crea `guildbot.db` en el directorio del proyecto. Para PostgreSQL, configura `DATABASE_URL`, por ejemplo:

```powershell
$env:DATABASE_URL = "postgresql+asyncpg://usuario:clave@localhost:5432/guildbot"
alembic upgrade head
```

Haz una copia de seguridad antes de actualizar la base de datos. Las migraciones futuras se aplican con `alembic upgrade head`.

## Permisos del servidor

Por defecto, solo administradores de Discord pueden crear actividades, registrar asistencia/resultados y administrar almacenamiento. Un administrador configura permisos por rol con `/rol_permisos`; por ejemplo, concede `activity.manage`, `activity.attendance`, `activity.results`, `activity.economy`, `activity.storage` y `activity.audit` según corresponda. Los líderes de una actividad también pueden registrar asistencia y resultados de sus propias actividades; los movimientos e informes de Silver requieren `activity.economy`.

## Comandos

- `/actividad_crear`: escribe solo la hora UTC en `inicio`, como `18` o `16:52`; `18` se completa como `18:00`. El bot asigna la próxima fecha UTC en que ocurra esa hora (hoy si aún no pasa, mañana si ya pasó). La ubicación se elige entre Bridgewatch, Thetford, Martlock, Caerleon, Lymhurst y Fort Sterling. Después, configura los cupos con `/actividad_rol_agregar`.
- `/actividades`, `/actividad_buscar`, `/actividad_inscritos`: consulta e historial por fecha, categoría, líder o participante.
- Los botones permiten unirse a un rol o cambiarse a otro si queda cupo; el anuncio muestra los cupos y miembros inscritos. Al cerrar la actividad, ya no se puede inscribir ni cambiar de rol. `/cancelar_inscripcion` cancela tu plaza.
- `/rol_juego_crear` y `/rol_juego_eliminar`: mantienen la lista de roles del juego. Los roles usados por actividades activas deben quitarse de esas actividades antes de eliminarlos.
- Al crearla, la actividad queda abierta. `/actividad_cerrar` cierra las inscripciones aunque queden cupos; `/actividad_finalizar` marca que ya terminó; `/actividad_cancelar` la cancela y `/actividad_archivar` archiva una finalizada.
- `/asistencia`: registra asistencia, ausencia o justificación; la llegada se registra con la hora UTC actual al marcar asistencia; la salida puede indicarse en formato `AAAA-MM-DD HH:mm`.
- `/actividad_resultado`: registra el resumen al finalizar.
- `/banco_crear`, `/ubicacion_crear`, `/actividad_botin`, `/botin_mover`: registra bancos, botín y movimientos físicos. Valor estimado y Silver real se mantienen separados.
- `/actividad_silver`: registra ingresos y gastos reales una vez finalizada la actividad. No vuelvas a registrar aquí un ingreso ya capturado en `Silver real recibido` de un objeto. No crea pagos ni mueve saldo entre cuentas.
- `/actividad_auditoria`: muestra cambios asociados a la actividad.
- Las fechas y horas de actividades e informes se muestran en UTC.

Las correcciones quedan en auditoría. No se implementan todavía liquidaciones ni pagos: requieren definir y aprobar las reglas de elegibilidad y reparto antes de mover Silver.

## Pruebas

```powershell
python -m pytest
```
