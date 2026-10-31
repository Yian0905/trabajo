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

- `/actividad_crear`: escribe solo la hora UTC en `inicio`, como `18` o `16:52`; `18` se completa como `18:00`. El bot asigna la próxima fecha UTC en que ocurra esa hora (hoy si aún no pasa, mañana si ya pasó). La ubicación se elige entre Bridgewatch, Thetford, Martlock, Caerleon, Lymhurst y Fort Sterling. Puedes escoger una plantilla para publicar sus cupos automáticamente; sin plantilla, configúralos después con `/actividad_rol_agregar`. El anuncio muestra quién la organiza.
- `/actividades`, `/actividad_buscar`, `/actividad_inscritos`: consulta e historial por fecha, categoría, líder o participante.
- Los botones permiten unirse a un rol o cambiarse a otro si queda cupo; el anuncio muestra los cupos y miembros inscritos. Al cerrar la actividad, ya no se puede inscribir ni cambiar de rol. `/cancelar_inscripcion` cancela tu plaza.
- `/rol_juego_crear` y `/rol_juego_eliminar`: mantienen la lista de roles del juego.
- `/crear_composicion`: guarda una plantilla indicando roles existentes y cupos, por ejemplo `DPS:3, Tank:1, Heler:1`. `/composiciones` las lista y `/eliminar_composicion` elimina una plantilla.
- Al crearla, la actividad queda abierta. En `/actividad_estado` selecciona la actividad por nombre y elige una acción en español: cerrar inscripciones, finalizar, cancelar o archivar.
- `/asistencia`: registra asistencia, ausencia o justificación; la llegada se registra con la hora UTC actual al marcar asistencia; la salida puede indicarse en formato `AAAA-MM-DD HH:mm`.
- `/actividad_resultado`: registra el resumen al finalizar.
- `/actividad_silver`: registra o corrige una sola cifra con el Silver total de una actividad finalizada. Ya no es necesario desglosar objetos, bancos ni ubicaciones; los registros antiguos se conservan.
- `/informe_semanal`: sin fechas usa la semana UTC actual (lunes 00:00 a domingo 23:59). También acepta `desde` y `hasta` UTC, y un porcentaje opcional para el gremio. El porcentaje se descuenta en cada actividad; el resto se divide en partes iguales entre sus asistentes marcados como `Asistió`. Luego el informe suma por Discord y muestra cuántas actividades asistió cada persona. Si no hay asistentes marcados, el resto queda sin repartir.
- `/actividad_auditoria`: muestra cambios asociados a la actividad.
- Las fechas y horas de actividades e informes se muestran en UTC.

Las correcciones quedan en auditoría. El informe calcula cuánto corresponde a cada persona, pero el bot no realiza transferencias ni pagos dentro del juego.

## Pruebas

```powershell
python -m pytest
```
