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
- `/actividades`: por defecto muestra actividades abiertas, cerradas y finalizadas pendientes de liquidación, con ID y mención del creador. Filtra por fecha UTC, estado, categoría, organizador o participante. Elige `Archivadas` o `Archivadas sin realizarse` para consultar el historial. `/actividad_inscritos` muestra las plazas confirmadas.
- Los botones permiten unirse, cambiar de rol si queda cupo, o tocar el mismo rol otra vez para cancelar la inscripción. En la tarjeta están **Cerrar**, **Finalizar** y **Registrar Silver**; solo se habilita la acción correspondiente al estado y cada clic verifica permisos. Los botones de roles completos siguen activos para salir; al cerrar, ya no se puede inscribir ni cambiar de rol.
- `/rol_juego_crear` y `/rol_juego_eliminar`: mantienen la lista de roles del juego.
- `/crear_composicion`: guarda una plantilla indicando roles existentes y cupos, por ejemplo `DPS:3, Tank:1, Heler:1`. `/composiciones` las lista y `/eliminar_composicion` elimina una plantilla.
- Al crearla, la actividad queda abierta. `/actividad_estado` solo sugiere actividades activas. Sus acciones son cerrar inscripciones, finalizar y archivar. Desde la tarjeta, **Gestionar** ofrece la acción válida. Si archivas una actividad abierta o cerrada porque no se realizó, debes indicar el motivo; el bot cancela las inscripciones y la conserva en el historial como no realizada. Si archivas una actividad finalizada, primero registra el resultado.
- `/asistencia`: elige la actividad y selecciona únicamente a sus inscritos confirmados. Marca hasta 25 personas por operación con el mismo estado (asistió, ausente o justificado); se puede navegar la lista si supera 25. La llegada usa la hora UTC actual por defecto y permite agregar salida o notas para la selección.
- `/actividad_resultado`: registra el resumen al finalizar.
- El botón **Registrar Silver** de la tarjeta registra o corrige el Silver total de una actividad finalizada. No crea una cuenta de pago; ya no es necesario desglosar objetos, bancos ni ubicaciones. Los registros antiguos se conservan.
- `/informe_semanal`: sin fechas usa la semana UTC anterior completa. También acepta `desde` y `hasta` UTC y un porcentaje para el gremio. Muestra el resumen y el detalle por actividad, con creador, Silver y participantes que asistieron. El botón **Crear cuenta de pago con este periodo** aparece cuando los datos están completos; usa las mismas fechas y porcentaje. El porcentaje se descuenta por actividad; el resto se reparte entre quienes asistieron y luego se suma por Discord. Las actividades ya incluidas en una cuenta no vuelven a contarse.
- `/pago_estado`: cambia el estado de un miembro entre `Pagado` y `No pagado`; antes del último pago pide confirmación porque cerrará la cuenta y archivará las actividades. `/pago_lote` permite marcar hasta 25 miembros en una sola operación: o se registran todos o ninguno. Mientras una cuenta está abierta, el Silver y la asistencia quedan congelados.
- `/pagos`: abre una sola tarjeta privada con un selector de cuentas (prioriza la cuenta abierta). El selector cambia entre cuentas; las pestañas muestran el resumen, actividades con ID y creador, y miembros con su estado de pago. Desde el panel se puede seleccionar a quiénes ya se pagó y marcarlos en lote; al liquidar el último pago pide confirmación y archiva las actividades. `/pago_estado` y `/pago_lote` quedan como atajos. Si la cuenta abierta aún no tiene pagos hechos, `/pago_cancelar` permite corregir los datos y volver a calcular.
- `/historial_purgar`: administrador del servidor puede previsualizar por fechas UTC o todo el historial y confirmar en un segundo paso. Elimina actividades de todos los estados, incluidas archivadas, y también las cuentas de pago vinculadas, tanto pendientes como pagadas, sus saldos y pagos. La vista previa incluye IDs, estado y creador; si un rango selecciona una cuenta de pago, se incluyen también todas las actividades asociadas para no dejar la cuenta incompleta. Conserva la auditoría de la eliminación y retira los anuncios de Discord cuando es posible.
- `/actividad_auditoria`: muestra cambios asociados a la actividad.
- Las fechas y horas de actividades e informes se muestran en UTC.

Las correcciones quedan en auditoría. El bot registra si se hizo el pago, pero no transfiere Silver dentro del juego. Esta mejora no requiere migración; si actualizas desde una versión anterior al sistema de pagos, ejecuta `alembic upgrade head` una sola vez.

## Pruebas

```powershell
python -m pytest
```
