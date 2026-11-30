from django.urls import path

from . import views

app_name = "alto"

urlpatterns = [
    path("", views.inicio, name="inicio"),
    path("consulta/estado/", views.estado_consulta, name="estado_consulta"),
    path("iua/", views.cargar_iua, name="cargar_iua"),
    path("iua/columnas/", views.elegir_columnas_iua, name="elegir_columnas_iua"),
    path("vista-previa/", views.vista_previa, name="vista_previa"),
    path("exportar/", views.exportar, name="exportar"),
    path("descargar/", views.descargar, name="descargar"),
]
