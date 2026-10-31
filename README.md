# Bot de actividades para Albion Online

Bot de Discord para publicar actividades de Albion con cupos por rol, registrar asistencia y resultados, y calcular el reparto de Silver. Los datos se ingresan manualmente; no hay integración automática con Albion Online.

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
- `/actividades`: muestra las actividades recientes; puedes filtrar por fecha UTC, categoría, organizador o participante. `/actividad_inscritos` muestra el detalle de plazas confirmadas.
- Los botones permiten unirse, cambiar de rol si queda cupo, o tocar el mismo rol otra vez para cancelar la inscripción. Los botones de roles completos siguen activos para que sus inscritos puedan salir; si alguien nuevo los pulsa, el bot indica que están llenos. Al cerrar la actividad, ya no se puede inscribir ni cambiar de rol.
- `/rol_juego_crear` y `/rol_juego_eliminar`: mantienen la lista de roles del juego.
- `/crear_composicion`: guarda una plantilla indicando roles existentes y cupos, por ejemplo `DPS:3, Tank:1, Heler:1`. `/composiciones` las lista y `/eliminar_composicion` elimina una plantilla.
- Al crearla, la actividad queda abierta. En `/actividad_estado` selecciona la actividad por nombre y elige una acción en español: cerrar inscripciones, finalizar, cancelar o archivar.
- `/asistencia`: registra asistencia, ausencia o justificación para una persona; la llegada usa la hora UTC actual. `/asistencia_lote` permite seleccionar hasta 25 inscritos confirmados para marcarlos como asistentes. Puedes repetirlo por grupos; los no seleccionados no cambian.
- `/actividad_resultado`: registra el resumen al finalizar.
- `/actividad_silver`: registra o corrige una sola cifra con el Silver total de una actividad finalizada. Ya no es necesario desglosar objetos, bancos ni ubicaciones; los registros antiguos se conservan.
- `/informe_semanal`: sin fechas usa la semana UTC actual (lunes 00:00 a domingo 23:59). También acepta `desde` y `hasta` UTC y un porcentaje para el gremio. El porcentaje se descuenta por actividad; el resto se reparte entre sus asistentes marcados como `Asistió`, y luego se suma por Discord. El informe incluye el botón **Crear cuenta de pago con este periodo**, que reutiliza las fechas y el porcentaje mostrados. Las actividades ya incluidas en una cuenta no vuelven a contarse.
- `/pagar`: crea una cuenta para la semana UTC anterior completa, o para el periodo indicado. Usa el mismo cálculo que el informe y deja cada pago como `No pagado`.
- `/pago_estado`: cambia el estado de un miembro entre `Pagado` y `No pagado`; antes del último pago pide confirmación porque cerrará la cuenta y archivará las actividades. `/pago_lote` permite marcar hasta 25 miembros como pagados en una operación; puedes repetirlo por grupos. Mientras una cuenta está abierta, el Silver y la asistencia quedan congelados.
- `/pagos`: muestra cuentas recientes y el estado de cada miembro. Si la cuenta está abierta y aún no se pagó a nadie, `/pago_cancelar` la cancela para poder corregir los datos y volver a calcular.
- `/actividad_auditoria`: muestra cambios asociados a la actividad.
- Las fechas y horas de actividades e informes se muestran en UTC.

Las correcciones quedan en auditoría. El bot registra si se hizo el pago, pero no transfiere Silver dentro del juego. Esta mejora no requiere migración; si actualizas desde una versión anterior al sistema de pagos, ejecuta `alembic upgrade head` una sola vez.

## Pruebas

```powershell
python -m pytest
```
