# Bot de actividades para Albion Online

Bot de Discord modular para gestionar actividades del gremio. En esta primera etapa incluye actividades, inscripciones, lista de espera, asistencia, resultados, botín, ubicaciones, movimientos de almacenamiento y auditoría. Los datos se ingresan manualmente; no hay integración automática con Albion Online.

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

- `/actividad_crear`: crea y publica una actividad. La fecha debe incluir zona horaria, por ejemplo `2026-11-01T19:30:00-05:00`.
- `/actividades`, `/actividad_buscar`, `/actividad_inscritos`: consulta e historial por fecha, categoría, líder o participante.
- `/inscribirme`, `/cancelar_inscripcion`: gestiona la plaza del usuario. Si se libera un cupo, se promociona al siguiente en espera.
- `/inscripcion_gestionar`: permite al líder o a un rol autorizado confirmar/rechazar inscripciones y asociar el personaje.
- `/actividad_estado`: cambia el estado respetando las transiciones válidas.
- `/asistencia`: registra asistencia, ausencia o justificación; llegada/salida usan fecha ISO 8601 con zona horaria.
- `/actividad_resultado`: registra el resumen al finalizar.
- `/banco_crear`, `/ubicacion_crear`, `/actividad_botin`, `/botin_mover`: registra bancos, botín y movimientos físicos. Valor estimado y Silver real se mantienen separados.
- `/actividad_silver`: registra ingresos y gastos reales una vez finalizada la actividad. No vuelvas a registrar aquí un ingreso ya capturado en `Silver real recibido` de un objeto. No crea pagos ni mueve saldo entre cuentas.
- `/actividad_auditoria`: muestra cambios asociados a la actividad.
- `/configurar_zona_horaria`: establece la zona IANA del servidor, por ejemplo `America/Bogota`; se usa en informes semanales.

Las correcciones quedan en auditoría. No se implementan todavía liquidaciones ni pagos: requieren definir y aprobar las reglas de elegibilidad y reparto antes de mover Silver.

## Pruebas

```powershell
python -m pytest
```
