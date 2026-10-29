"""Catálogo multirrubro de la prueba de estrés (SPEC-STRESS-24 §24.2.2-3)."""

# (código SKU, nombre, IVA, proveedores)
CATEGORIES = [
    ('ALM', 'Almacén', '21.00', ['Mayorista Almacén Norte', 'Distribuidora Bazar y Hogar']),
    ('BEB', 'Bebidas', '21.00', ['Distribuidora de Bebidas del Sur', 'Mayorista Almacén Norte']),
    ('LAC', 'Lácteos', '21.00', ['Lácteos La Pradera']),
    ('FIA', 'Fiambrería y Quesos', '21.00', ['Fiambres Don Ernesto', 'Lácteos La Pradera']),
    ('CAR', 'Carnicería y Pollería', '10.50', ['Frigorífico El Bovino', 'Avícola Granja']),
    ('VER', 'Verdulería y Frutas', '10.50', ['Mercado Central Frutihortícola']),
    ('PAN', 'Panadería', '10.50', ['Panificadora Central']),
    ('GOL', 'Golosinas y Snacks', '21.00', ['Golosinas Dulce Mundo']),
    ('LIM', 'Limpieza', '21.00', ['Química Limpia SRL']),
    ('PER', 'Perfumería', '21.00', ['Perfumería Mayorista Aroma']),
    ('BAZ', 'Bazar y Ferretería', '21.00', ['Bulonera Industrial', 'Distribuidora Bazar y Hogar']),
    ('GRA', 'Granel y Dietética', '21.00', ['Dietética Granos del Sur', 'Alimentos Balanceados Mascota Feliz']),
]

SUPPLIERS = [
    'Mayorista Almacén Norte', 'Distribuidora de Bebidas del Sur',
    'Lácteos La Pradera', 'Fiambres Don Ernesto', 'Frigorífico El Bovino', 'Avícola Granja',
    'Mercado Central Frutihortícola', 'Panificadora Central', 'Golosinas Dulce Mundo',
    'Química Limpia SRL', 'Perfumería Mayorista Aroma', 'Bulonera Industrial',
    'Distribuidora Bazar y Hogar', 'Dietética Granos del Sur', 'Alimentos Balanceados Mascota Feliz',
]
# Por categoría: cantidad de SKUs y plantillas (base, unidad, costo mín, costo máx, vence, días de vida)
TEMPLATES = {
    'ALM': (80, [
        ('Arroz largo fino {v}', 'unidad', 1100, 2600, False, 0, ['1 kg', '500 g', 'parboil 1 kg', 'integral 1 kg']),
        ('Fideos {v}', 'unidad', 700, 1900, False, 0, ['spaghetti 500 g', 'tirabuzón 500 g', 'mostachol 500 g', 'moño 500 g', 'cabello de ángel 500 g']),
        ('Harina {v}', 'unidad', 600, 1500, False, 0, ['000 1 kg', '0000 1 kg', 'leudante 1 kg', 'integral 1 kg']),
        ('Aceite {v}', 'unidad', 2400, 6900, False, 0, ['girasol 900 ml', 'girasol 1.5 L', 'mezcla 900 ml', 'oliva 500 ml']),
        ('Yerba mate {v}', 'unidad', 2600, 5200, False, 0, ['1 kg', '500 g', 'suave 1 kg', 'con palo 1 kg']),
        ('Azúcar {v}', 'unidad', 900, 1700, False, 0, ['1 kg', 'mascabo 500 g']),
        ('Atún {v}', 'unidad', 1800, 3400, False, 0, ['al natural 170 g', 'en aceite 170 g', 'desmenuzado 170 g']),
        ('Tomate {v}', 'unidad', 600, 1500, False, 0, ['triturado 520 g', 'perita lata 400 g', 'puré 520 g']),
        ('Arvejas {v}', 'unidad', 500, 1100, False, 0, ['lata 300 g', 'secas 400 g']),
        ('Café {v}', 'unidad', 3500, 9800, False, 0, ['molido 250 g', 'instantáneo 170 g', 'en granos 500 g']),
        ('Galletitas {v}', 'unidad', 600, 1800, False, 0, ['de agua 300 g', 'dulces 300 g', 'rellenas 120 g', 'crackers 200 g']),
        ('Mayonesa {v}', 'unidad', 900, 2600, False, 0, ['250 g', '500 g', 'light 250 g']),
        ('Combo Desayuno {v}', 'paquete', 4200, 7600, False, 0, ['café + galletitas', 'mate cocido + bizcochos', 'té + mermelada']),
    ]),
    'BEB': (55, [
        ('Gaseosa cola {v}', 'unidad', 1300, 3200, False, 0, ['2.25 L', '1.5 L', '500 ml', 'zero 2.25 L']),
        ('Gaseosa lima-limón {v}', 'unidad', 1200, 2900, False, 0, ['2.25 L', '1.5 L', '500 ml']),
        ('Agua mineral {v}', 'unidad', 500, 1500, False, 0, ['2 L', '500 ml', 'con gas 1.5 L', 'bidón 6.25 L']),
        ('Cerveza {v}', 'unidad', 1000, 3300, False, 0, ['lata 473 ml', 'botella 1 L', 'IPA 473 ml', 'negra 473 ml']),
        ('Vino tinto {v}', 'unidad', 2200, 9500, False, 0, ['malbec 750 ml', 'cabernet 750 ml', 'tetra 1 L']),
        ('Jugo {v}', 'unidad', 700, 2100, False, 0, ['naranja 1 L', 'durazno 1 L', 'en polvo x 18']),
        ('Pack Gaseosa {v}', 'caja', 7500, 16000, False, 0, ['x6 2.25 L', 'x12 500 ml']),
        ('Fernet {v}', 'unidad', 9000, 14500, False, 0, ['750 ml', '1 L']),
    ]),
    'LAC': (40, [
        ('Leche {v}', 'unidad', 900, 1700, True, 12, ['entera 1 L', 'descremada 1 L', 'larga vida 1 L', 'chocolatada 1 L']),
        ('Yogur {v}', 'unidad', 700, 2100, True, 25, ['bebible frutilla 1 L', 'firme vainilla 190 g', 'griego 160 g']),
        ('Manteca {v}', 'unidad', 1400, 2800, True, 60, ['200 g', '100 g']),
        ('Crema de leche {v}', 'unidad', 1300, 2900, True, 20, ['200 ml', '350 ml']),
        ('Queso crema {v}', 'unidad', 1200, 2600, True, 30, ['290 g', 'light 290 g']),
        ('Dulce de leche {v}', 'unidad', 1500, 3500, True, 120, ['400 g', 'repostero 1 kg']),
        ('Ricota {v}', 'unidad', 1300, 2400, True, 10, ['500 g']),
    ]),
    'FIA': (35, [
        ('Jamón cocido {v}', 'kg', 9000, 18000, True, 18, ['natural', 'feteado', 'calidad superior']),
        ('Salame {v}', 'kg', 11000, 22000, True, 60, ['milán', 'tandilero', 'picado fino']),
        ('Queso {v}', 'kg', 8000, 19000, True, 45, ['tybo', 'cremoso', 'pategrás', 'reggianito', 'mozzarella', 'provolone']),
        ('Mortadela {v}', 'kg', 5500, 9000, True, 20, ['con pistacho', 'clásica']),
        ('Bondiola {v}', 'kg', 16000, 25000, True, 40, ['curada', 'feteada']),
        ('Paleta cocida {v}', 'kg', 6000, 9500, True, 18, ['clásica']),
    ]),
    'CAR': (30, [
        ('{v}', 'kg', 7000, 18000, True, 5, ['Asado de tira', 'Vacío', 'Nalga', 'Bola de lomo', 'Carne picada común',
                                             'Carne picada especial', 'Matambre', 'Osobuco', 'Peceto', 'Cuadril', 'Entraña',
                                             'Bife angosto', 'Chorizo parrillero', 'Morcilla', 'Costilla de cerdo',
                                             'Bondiola de cerdo fresca', 'Pechito de cerdo']),
        ('Pollo {v}', 'kg', 3200, 9500, True, 4, ['entero', 'pata-muslo', 'pechuga', 'alitas', 'suprema', 'milanesa',
                                                   'hamburguesa casera']),
    ]),
    'VER': (40, [
        ('{v}', 'kg', 700, 4200, True, 9, ['Papa', 'Batata', 'Cebolla', 'Tomate redondo', 'Tomate perita', 'Zanahoria',
                                         'Zapallo anco', 'Zapallito', 'Lechuga', 'Morrón rojo', 'Morrón verde', 'Berenjena',
                                         'Pepino', 'Ajo', 'Acelga', 'Espinaca', 'Choclo', 'Remolacha', 'Brócoli',
                                         'Manzana roja', 'Manzana verde', 'Banana', 'Naranja', 'Mandarina', 'Limón',
                                         'Pera', 'Durazno', 'Frutilla', 'Kiwi', 'Uva', 'Palta', 'Ananá', 'Melón',
                                         'Sandía', 'Pomelo', 'Ciruela', 'Cebolla de verdeo', 'Puerro', 'Apio', 'Rúcula']),
    ]),
    'PAN': (25, [
        ('Pan {v}', 'kg', 1800, 3800, True, 2, ['francés', 'de campo', 'integral', 'de salvado', 'felipe']),
        ('Facturas {v}', 'kg', 4500, 7900, True, 2, ['surtidas', 'medialunas de manteca', 'medialunas de grasa']),
        ('Bizcochos {v}', 'kg', 3500, 6000, True, 7, ['de grasa', 'agridulces']),
        ('Prepizza {v}', 'unidad', 900, 1900, True, 4, ['x1', 'x2', 'integral x1']),
        ('Pan lactal {v}', 'unidad', 1700, 3200, True, 10, ['blanco 380 g', 'integral 380 g', 'sin TACC 300 g']),
        ('Budín {v}', 'unidad', 1300, 3200, True, 30, ['vainilla', 'limón', 'marmolado']),
        ('Combo Merienda {v}', 'paquete', 3200, 6000, True, 2, ['medialunas x6 + leche', 'facturas x6 + café']),
    ]),
    'GOL': (50, [
        ('Alfajor {v}', 'unidad', 400, 1600, True, 120, ['simple chocolate', 'triple chocolate', 'blanco', 'de maicena', 'de fruta']),
        ('Chocolate {v}', 'unidad', 900, 4200, True, 240, ['con leche 100 g', 'amargo 100 g', 'con almendras 100 g', 'blanco 80 g']),
        ('Caramelos {v}', 'unidad', 600, 1600, False, 0, ['frutales 150 g', 'masticables 100 g', 'de miel 100 g']),
        ('Chicles {v}', 'unidad', 300, 900, False, 0, ['menta', 'tutti frutti']),
        ('Papas fritas {v}', 'unidad', 900, 2900, True, 120, ['clásicas 140 g', 'onduladas 140 g', 'pay 100 g']),
        ('Palitos salados {v}', 'unidad', 500, 1300, True, 120, ['120 g']),
        ('Turrón {v}', 'unidad', 300, 800, True, 180, ['de maní', 'blando']),
        ('Chupetín {v}', 'unidad', 150, 500, False, 0, ['frutal', 'con chicle']),
    ]),
    'LIM': (40, [
        ('Lavandina {v}', 'unidad', 700, 1900, False, 0, ['1 L', '2 L', 'en gel 700 ml']),
        ('Detergente {v}', 'unidad', 900, 2600, False, 0, ['500 ml', '750 ml', 'concentrado 300 ml']),
        ('Jabón en polvo {v}', 'unidad', 2300, 6900, False, 0, ['800 g', '3 kg']),
        ('Suavizante {v}', 'unidad', 1400, 3800, False, 0, ['900 ml', '3 L']),
        ('Limpiador {v}', 'unidad', 900, 2500, False, 0, ['piso lavanda 900 ml', 'multiuso 500 ml', 'vidrios 500 ml']),
        ('Esponja {v}', 'paquete', 400, 1300, False, 0, ['x3', 'acero x2']),
        ('Bolsas de residuo {v}', 'paquete', 700, 2000, False, 0, ['50x70 x10', '60x90 x10']),
        ('{v} suelto', 'litro', 500, 1500, False, 0, ['Lavandina', 'Detergente', 'Suavizante', 'Desengrasante']),
    ]),
    'PER': (40, [
        ('Shampoo {v}', 'unidad', 1800, 6500, False, 0, ['400 ml', '750 ml', 'anticaspa 400 ml']),
        ('Acondicionador {v}', 'unidad', 1800, 6500, False, 0, ['400 ml', '750 ml']),
        ('Jabón de tocador {v}', 'unidad', 400, 1500, False, 0, ['90 g', 'glicerina 125 g', 'pack x3']),
        ('Pasta dental {v}', 'unidad', 900, 3200, False, 0, ['90 g', 'blanqueadora 90 g', 'infantil 50 g']),
        ('Desodorante {v}', 'unidad', 1700, 4200, False, 0, ['aerosol 150 ml', 'roll-on 50 ml']),
        ('Papel higiénico {v}', 'paquete', 1300, 5200, False, 0, ['x4 30 m', 'x12 30 m', 'doble hoja x4']),
        ('Pañales {v}', 'paquete', 7000, 19000, False, 0, ['M x30', 'G x30', 'XG x28']),
        ('Toallitas {v}', 'paquete', 900, 3200, False, 0, ['húmedas x50', 'femeninas x8']),
    ]),
    'BAZ': (35, [
        ('Pilas {v}', 'paquete', 1200, 4500, False, 0, ['AA x2', 'AAA x2', 'AA x4 alcalinas']),
        ('Lamparita LED {v}', 'unidad', 900, 3200, False, 0, ['9 W', '12 W', '15 W']),
        ('Cable unipolar {v}', 'm', 300, 1100, False, 0, ['1.5 mm', '2.5 mm', '4 mm']),
        ('Manguera {v}', 'm', 500, 1600, False, 0, ['1/2"', '3/4"']),
        ('Cinta {v}', 'unidad', 600, 2500, False, 0, ['aisladora', 'de embalar', 'de papel']),
        ('Tornillos {v}', 'caja', 900, 3500, False, 0, ['autoperforantes x100', 'para madera x100', 'tarugos 8 mm x50']),
        ('Encendedor {v}', 'unidad', 400, 1300, False, 0, ['descartable', 'de cocina']),
        ('Vasos descartables {v}', 'paquete', 700, 2200, False, 0, ['x50 200 ml', 'térmicos x25']),
        ('Cadena {v}', 'm', 1200, 3800, False, 0, ['eslabón 4 mm', 'eslabón 6 mm']),
        ('Bolsa de carbón {v}', 'unidad', 3000, 7000, False, 0, ['4 kg', '10 kg']),
        ('Hilo de nylon {v}', 'm', 50, 200, False, 0, ['para tender']),
    ]),
    'GRA': (30, [
        ('{v} a granel', 'kg', 3000, 22000, True, 120, ['Almendras', 'Nueces mariposa', 'Maní tostado', 'Pasas de uva',
                                                       'Castañas de cajú', 'Mix frutos secos', 'Avena arrollada',
                                                       'Lentejas', 'Garbanzos', 'Porotos', 'Arroz yamaní',
                                                       'Semillas de girasol', 'Chía', 'Harina de almendras',
                                                       'Granola', 'Coco rallado', 'Polenta', 'Té en hebras']),
        ('Alimento balanceado {v}', 'kg', 2200, 6500, True, 240, ['perro adulto', 'perro cachorro', 'gato adulto',
                                                                   'gato castrado', 'perro razas pequeñas', 'aves']),
        ('Alimento balanceado {v}', 'paquete', 18000, 52000, True, 240, ['perro 15 kg', 'gato 7.5 kg']),
    ]),
}

FRACTIONAL_UNITS = ('kg', 'litro', 'lt', 'm')
# Peso del rubro en la rotación (ventas): almacén, bebidas, panadería y verdulería mueven más
CATEGORY_ROTATION = {
    'ALM': 1.3, 'BEB': 1.5, 'LAC': 1.2, 'FIA': 1.0, 'CAR': 1.1, 'VER': 1.2,
    'PAN': 1.6, 'GOL': 1.0, 'LIM': 0.6, 'PER': 0.5, 'BAZ': 0.35, 'GRA': 0.5,
}

FIRST_NAMES = ['María', 'Juan', 'Lucía', 'Carlos', 'Sofía', 'Martín', 'Valentina', 'Diego', 'Camila', 'Pablo',
               'Florencia', 'Javier', 'Agustina', 'Lucas', 'Romina', 'Facundo', 'Natalia', 'Gustavo', 'Paula',
               'Hernán', 'Carolina', 'Sebastián', 'Mariana', 'Federico', 'Gabriela', 'Matías', 'Silvina', 'Nicolás']
LAST_NAMES = ['González', 'Rodríguez', 'Gómez', 'Fernández', 'López', 'Díaz', 'Martínez', 'Pérez', 'García',
              'Sánchez', 'Romero', 'Sosa', 'Álvarez', 'Torres', 'Ruiz', 'Ramírez', 'Flores', 'Acosta', 'Benítez',
              'Medina', 'Herrera', 'Suárez', 'Aguirre', 'Giménez', 'Gutiérrez', 'Pereyra', 'Molina', 'Castro']
BUSINESS_NAMES = ['Rotisería', 'Pizzería', 'Bar', 'Kiosco', 'Comedor', 'Parrilla', 'Cafetería', 'Almacén',
                  'Hostería', 'Club', 'Escuela', 'Sandwichería']
