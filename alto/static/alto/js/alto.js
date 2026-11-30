(function () {
  "use strict";

  /* ---------- Lectura de S0019_DATA en curso: sondeo del estado y recarga al terminar ---------- */
  const progreso = document.getElementById("progreso");
  if (progreso) {
    const segundos = document.getElementById("segundos");
    const url = progreso.dataset.url;
    const sondear = function () {
      fetch(url, { headers: { Accept: "application/json" }, cache: "no-store" })
        .then(function (r) { return r.json(); })
        .then(function (estado) {
          if (estado.estado === "corriendo") {
            segundos.textContent = estado.segundos;
            setTimeout(sondear, 2000);
          } else if (progreso.dataset.hayDatos === "1" && estado.estado === "ok") {
            // Ya hay datos en pantalla: no se recarga para no perder lo que se esté digitando.
            const boton = document.getElementById("ver-actualizado");
            progreso.querySelector(".spinner").hidden = true;
            document.getElementById("progreso-texto").textContent = "Hay datos actualizados de S0019_DATA.";
            boton.hidden = false;
            boton.addEventListener("click", function () { window.location.reload(); });
          } else {
            window.location.reload();
          }
        })
        .catch(function () { setTimeout(sondear, 4000); });
    };
    setTimeout(sondear, 1500);
  }

  /* ---------- Maniobras de alto impacto ---------- */
  const formulario = document.getElementById("form-informe");
  if (!formulario) { return; }

  const marcarTodos = document.getElementById("marcar-todos");
  const chks = Array.prototype.slice.call(formulario.querySelectorAll(".chk-maniobra"));
  const filas = Array.prototype.slice.call(formulario.querySelectorAll("#tabla-maniobras tbody tr"));
  const filtro = document.getElementById("filtro-maniobras");
  const resumen = document.getElementById("resumen-maniobras");
  function campoFecha(fila) { return fila.querySelector(".fecha-estimada"); }   // solo las maniobras abiertas lo tienen
  function haySeleccion() { return chks.some(function (c) { return c.checked; }); }

  function actualizarVista() {
    const hayMarcadas = haySeleccion();
    const texto = filtro ? filtro.value.trim().toLowerCase() : "";
    let abiertasVisibles = 0, conFecha = 0, visibles = 0;
    filas.forEach(function (fila) {
      const incluida = !hayMarcadas || fila.querySelector(".chk-maniobra").checked;   // sin marcas = todas
      const coincide = !texto || fila.dataset.maniobra.toLowerCase().indexOf(texto) !== -1;
      fila.hidden = !coincide;
      const campo = campoFecha(fila);
      if (campo) { campo.classList.toggle("sin-fecha", incluida && !campo.value); }
      if (!fila.hidden) {
        visibles += 1;
        if (campo) {
          abiertasVisibles += 1;
          if (campo.value) { conFecha += 1; }
        }
      }
    });
    if (resumen) {
      resumen.textContent = visibles
        ? conFecha + " de " + abiertasVisibles + " maniobras abiertas visibles con fecha estimada."
        : "No hay maniobras para mostrar con el filtro actual.";
    }
    if (marcarTodos) {
      marcarTodos.checked = chks.length > 0 && chks.every(function (c) { return c.checked; });
      marcarTodos.indeterminate = !marcarTodos.checked && chks.some(function (c) { return c.checked; });
    }
  }

  if (marcarTodos) {
    marcarTodos.addEventListener("change", function () {
      chks.forEach(function (c) { c.checked = marcarTodos.checked; });
      actualizarVista();
    });
  }
  chks.forEach(function (c) { c.addEventListener("change", actualizarVista); });
  if (filtro) { filtro.addEventListener("input", actualizarVista); }
  filas.forEach(function (fila) {
    const campo = campoFecha(fila);
    if (campo) { campo.addEventListener("input", actualizarVista); }
  });

  /* Enter dentro de un campo no debe generar el informe por accidente. */
  formulario.addEventListener("keydown", function (evento) {
    if (evento.key === "Enter" && evento.target.tagName === "INPUT" && evento.target.type !== "submit") {
      evento.preventDefault();
    }
  });

  actualizarVista();
})();
