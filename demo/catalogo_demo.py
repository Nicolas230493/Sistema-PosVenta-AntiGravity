"""
Catálogo realista para la base de demostración: marcas y presentaciones del mercado argentino.

Cada rubro: (nombre, IVA, días de vida útil o 0, proveedores, productos).
Cada producto: "Nombre|precio de venta" o "Nombre|precio|unidad" (unidad por defecto: unidad).
Los precios son de góndola aproximados (ARS); el costo se deriva con un margen típico del rubro.
"""

SUPPLIERS = [
    # (nombre, teléfono, email, dirección)
    ('Distribuidora Maxiconsumo', '1143215500', 'ventas@maxiconsumo-demo.com.ar', 'Av. Juan B. Justo 5200, CABA'),
    ('Mayorista Diarco', '1147890011', 'pedidos@diarco-demo.com.ar', 'Av. Gral. Paz 11200, Villa Lugano'),
    ('Coca-Cola FEMSA (preventa)', '0800555262', 'preventa@femsa-demo.com.ar', 'Av. Amancio Alcorta 3505, CABA'),
    ('Quilmes Distribuidora Zona Oeste', '1146504400', 'zonaoeste@quilmes-demo.com.ar', 'Ruta 3 km 22, San Justo'),
    ('Bodegas y Licores del Plata', '1145671230', 'pedidos@licoresdelplata-demo.com.ar', 'Av. Rivadavia 9800, CABA'),
    ('La Serenísima Distribución', '1142349900', 'ventas@serenisima-demo.com.ar', 'Calle 7 N° 1500, Gral. Rodríguez'),
    ('Fiambres Don Ernesto', '1144556677', 'donernesto@fiambres-demo.com.ar', 'Av. San Martín 3400, Caseros'),
    ('Frigorífico El Bovino', '1146601122', 'ventas@elbovino-demo.com.ar', 'Ruta 4 km 8, Isidro Casanova'),
    ('Avícola La Granja', '1148883344', 'pedidos@avicolalagranja-demo.com.ar', 'Camino de Cintura 4500, Esteban Echeverría'),
    ('Mercado Central - Puesto 214', '1146223300', 'puesto214@mcba-demo.com.ar', 'Autopista Riccheri y Boulogne Sur Mer, Tapiales'),
    ('Panificadora San Cayetano', '1146547788', 'sancayetano@panificadora-demo.com.ar', 'Av. Rivadavia 11500, Liniers'),
    ('Golosinas Dulce Mundo', '1145557788', 'dulcemundo@golosinas-demo.com.ar', 'Av. Eva Perón 4300, CABA'),
    ('Química Limpia SRL', '1142228899', 'ventas@quimicalimpia-demo.com.ar', 'Av. Mitre 2100, Avellaneda'),
    ('Perfumería Mayorista Aroma', '1143339911', 'aroma@perfumeria-demo.com.ar', 'Av. Corrientes 2900, CABA'),
    ('Congelados del Sur', '1142661100', 'pedidos@congeladosdelsur-demo.com.ar', 'Av. Hipólito Yrigoyen 8800, Lomas de Zamora'),
    ('Alimentos Balanceados Mascota Feliz', '1144912233', 'mascotafeliz@balanceados-demo.com.ar', 'Ruta 8 km 30, Pilar'),
    ('Bazar y Descartables Once', '1149512020', 'ventas@bazaronce-demo.com.ar', 'Av. Pueyrredón 300, CABA'),
]

# código: (nombre, IVA, vida útil en días (0 = no vence), margen mín, margen máx, proveedores, productos)
CATEGORIES = {
    'ALM': ('Almacén', '21.00', 0, 1.28, 1.45, ['Distribuidora Maxiconsumo', 'Mayorista Diarco'], """
Yerba Mate Playadito 1 kg|5900
Yerba Mate Playadito 500 g|3100
Yerba Mate Taragüi con palo 1 kg|5400
Yerba Mate Taragüi 500 g|2850
Yerba Mate Rosamonte 1 kg|5600
Yerba Mate Cruz de Malta 1 kg|5300
Yerba Mate CBSé Hierbas Serranas 500 g|3300
Yerba Mate La Merced Barbacuá 500 g|3900
Yerba Mate Unión Suave 1 kg|5100
Yerba Mate Amanda 1 kg|5200
Arroz Gallo Oro 1 kg|2350
Arroz Gallo Doble Carolina 1 kg|2100
Arroz Lucchetti largo fino 1 kg|1950
Arroz Molinos Ala parboil 1 kg|2200
Arroz Gallo Integral 1 kg|2600
Fideos Matarazzo Spaghetti 500 g|1850
Fideos Matarazzo Tirabuzón 500 g|1850
Fideos Lucchetti Mostachol 500 g|1350
Fideos Lucchetti Spaghetti 500 g|1350
Fideos Don Vicente Tallarín al huevo 500 g|2900
Fideos Terrabusi Moñito 500 g|1700
Fideos Favorita Codito 500 g|990
Fideos Knorr Cabello de Ángel 500 g|1450
Harina Pureza 0000 1 kg|1350
Harina Blancaflor leudante 1 kg|1650
Harina Favorita 000 1 kg|950
Harina Morixe 0000 1 kg|1100
Premezcla Pureza para pizza 1 kg|2300
Polenta Presto Pronta 500 g|1250
Polenta Maizena instantánea 500 g|1400
Aceite Natura Girasol 1.5 L|4300
Aceite Natura Girasol 900 ml|2700
Aceite Cocinero Girasol 1.5 L|3900
Aceite Cañuelas Girasol 900 ml|2350
Aceite Cocinero Mezcla 900 ml|2150
Aceite de Oliva Lira Extra Virgen 500 ml|9800
Aceite de Oliva Cocinero Extra Virgen 500 ml|8900
Azúcar Ledesma 1 kg|1500
Azúcar Chango 1 kg|1350
Azúcar Ledesma Mascabo 500 g|2100
Edulcorante Hileret Clásico 250 ml|2800
Edulcorante Chuker 200 ml|2400
Sal fina Celusal 500 g|900
Sal gruesa Dos Anclas 1 kg|1100
Sal fina Dos Anclas Light 250 g|1300
Café La Virginia Clásico molido 250 g|5900
Café Cabrales Torrado molido 250 g|6400
Café Nescafé Dolca suave 170 g|7800
Café Nescafé Gold 100 g|9500
Té La Virginia x 50 saquitos|1300
Té Taragüi x 50 saquitos|1250
Mate Cocido Cruz de Malta x 50|1900
Mate Cocido Taragüi x 25|1100
Cacao Nesquik 360 g|4200
Cacao Toddy 360 g|3600
Leche en Polvo La Serenísima 800 g|11500
Galletitas Criollitas 3 x 100 g|1850
Galletitas Express 3 x 101 g|1750
Galletitas Traviata 303 g|1950
Galletitas Lincoln Terrabusi 153 g|1300
Galletitas Oreo 118 g|1350
Galletitas Pepitos 119 g|1450
Galletitas Chocolinas 170 g|1700
Galletitas Variedad Terrabusi 400 g|2900
Galletitas Don Satur Bizcochos dulces 200 g|1050
Galletitas Don Satur Bizcochos salados 200 g|1050
Galletitas Diversión Arcor 400 g|2200
Galletitas Rumba 112 g|980
Galletitas Mana rellenas vainilla 145 g|850
Tostadas Riera clásicas 200 g|2100
Pan rallado Preferido 500 g|1300
Puré de tomate Arcor 520 g|950
Tomate triturado La Huerta 520 g|1050
Tomate perita entero Inca 400 g|1250
Salsa Lista Arcor Pizza 340 g|1150
Salsa Knorr Fileto 340 g|1450
Arvejas Inca lata 300 g|850
Choclo cremoso Arcor 300 g|1150
Lentejas Inca lata 300 g|1050
Garbanzos Inca 400 g|1650
Porotos Alubia Inca lata 300 g|1050
Atún La Campagnola al natural 170 g|3200
Atún Gomes da Costa en aceite 170 g|3300
Caballa Coqueiro en aceite 125 g|2600
Sardinas Robinson Crusoe en aceite 125 g|2300
Mayonesa Hellmann's clásica 237 g|2400
Mayonesa Hellmann's 475 g|3900
Mayonesa Natura 500 g|2600
Ketchup Hellmann's 250 g|1900
Mostaza Savora 250 g|1650
Salsa Golf Hellmann's 250 g|2100
Vinagre de alcohol Menoyo 1 L|1100
Aceto balsámico Dos Anclas 500 ml|2600
Caldo Knorr Verdura x 12|1700
Caldo Knorr Gallina x 12|1700
Sopa Knorr Quick Cabellos 5 u|1450
Puré instantáneo Maggi 125 g|1300
Mermelada Arcor Durazno 454 g|2200
Mermelada BC Frutilla light 390 g|2900
Dulce de batata Esnaola 500 g|2800
Gelatina Royal Frutilla 25 g|900
Flan Godet Vainilla 60 g|950
Postre Royal Chocolate 65 g|1050
Bizcochuelo Exquisita Vainilla 540 g|2900
Avena Quaker tradicional 400 g|2300
Copos de maíz Kellogg's Zucaritas 290 g|4900
Cereal Granix Granola 500 g|3700
Levadura Calsa seca 10 g|650
Polvo de hornear Royal 50 g|800
Esencia de vainilla Alicante 100 ml|1100
Condimento Alicante Orégano 25 g|850
Pimentón Alicante 50 g|1100
"""),
    'BSA': ('Bebidas sin Alcohol', '21.00', 0, 1.25, 1.40, ['Coca-Cola FEMSA (preventa)', 'Distribuidora Maxiconsumo'], """
Coca-Cola Original 2.25 L|3900
Coca-Cola Original 1.5 L|3000
Coca-Cola Original 500 ml|1600
Coca-Cola Sin Azúcar 2.25 L|3900
Coca-Cola Sin Azúcar 1.5 L|3000
Coca-Cola Original lata 354 ml|1300
Sprite 2.25 L|3500
Sprite 500 ml|1450
Fanta Naranja 2.25 L|3500
Fanta Naranja 500 ml|1450
Schweppes Pomelo 1.5 L|2900
Schweppes Tónica 1.5 L|2900
Pepsi 2.25 L|3300
Pepsi Black 1.5 L|2600
7Up 1.5 L|2600
Paso de los Toros Pomelo 1.5 L|2500
Manaos Cola 2.25 L|1500
Manaos Lima Limón 2.25 L|1500
Cunnington Pomelo 2.25 L|1700
Agua mineral Villavicencio 2 L|1500
Agua mineral Villavicencio 500 ml|900
Agua Villa del Sur 2 L|1250
Agua con gas Eco de los Andes 1.5 L|1350
Agua Glaciar 2 L|1100
Agua saborizada Levité Pomelo 1.5 L|1700
Agua saborizada Levité Manzana 1.5 L|1700
Agua saborizada Aquarius Naranja 1.5 L|2200
Agua saborizada Aquarius Pera 1.5 L|2200
Bidón de agua Ivess 6.25 L|2900
Jugo Cepita Naranja 1 L|2300
Jugo Cepita Multifruta 1 L|2300
Jugo Baggio Pronto Durazno 1 L|1400
Jugo Ades Manzana 1 L|2100
Jugo en polvo Tang Naranja 18 g|350
Jugo en polvo Clight Pomelo 7.5 g|450
Bebida isotónica Gatorade Manzana 500 ml|1900
Bebida isotónica Powerade Mountain Blast 500 ml|1700
Energizante Monster Energy 473 ml|2800
Energizante Speed Unlimited 250 ml|1600
Energizante Red Bull 250 ml|2700
Pack Coca-Cola Original x6 2.25 L|21500|caja
Pack Agua Villavicencio x6 2 L|8400|caja
Soda Sifón Ivess 2 L|1350
Amargo Serrano 1.5 L|2500
Tónica Paso de los Toros 1.5 L|2400
"""),
    'BCA': ('Bebidas con Alcohol', '21.00', 0, 1.25, 1.45, ['Quilmes Distribuidora Zona Oeste', 'Bodegas y Licores del Plata'], """
Cerveza Quilmes Clásica lata 473 ml|1750
Cerveza Quilmes Clásica 1 L retornable|2600
Cerveza Quilmes Clásica 340 ml porrón|1300
Cerveza Brahma lata 473 ml|1600
Cerveza Stella Artois lata 473 ml|2400
Cerveza Stella Artois 1 L|3800
Cerveza Andes Origen Rubia 473 ml|2100
Cerveza Patagonia Amber Lager 473 ml|2900
Cerveza Patagonia 24.7 Session IPA 473 ml|3000
Cerveza Heineken lata 473 ml|2500
Cerveza Heineken 1 L|3900
Cerveza Corona 710 ml|3700
Cerveza Imperial Golden lata 473 ml|2200
Cerveza Schneider lata 473 ml|1650
Cerveza Budweiser lata 473 ml|1900
Pack Cerveza Quilmes lata x6 473 ml|9900|paquete
Vino Toro Tinto 1 L tetra|2300
Vino Termidor Tinto 1 L tetra|2100
Vino Michel Torino Colección Malbec 750 ml|5900
Vino Santa Julia Malbec 750 ml|5500
Vino Alamos Malbec 750 ml|8900
Vino Trapiche Malbec 750 ml|6200
Vino Rutini Cabernet Malbec 750 ml|18500
Vino Emilia Malbec 750 ml|4900
Vino Benjamín Nieto Senetiner Malbec 750 ml|4800
Vino Luigi Bosca Malbec 750 ml|15900
Vino Santa Julia Chardonnay 750 ml|5500
Vino Dada N°1 750 ml|5200
Sidra La Victoria 720 ml|2900
Espumante Chandon Extra Brut 750 ml|16500
Fernet Branca 750 ml|14500
Fernet Branca 450 ml|9200
Fernet 1882 750 ml|9800
Aperitivo Gancia 950 ml|6900
Aperitivo Campari 750 ml|12500
Aperitivo Aperol 750 ml|11900
Vodka Smirnoff 700 ml|9900
Whisky Johnnie Walker Red Label 750 ml|29500
Gin Bombay Sapphire 750 ml|39500
Gin Beefeater 700 ml|31000
"""),
    'LAC': ('Lácteos', '21.00', 20, 1.22, 1.35, ['La Serenísima Distribución'], """
Leche La Serenísima Clásica 3% sachet 1 L|1550
Leche La Serenísima Liviana 1% sachet 1 L|1550
Leche La Serenísima Larga Vida 1 L|1950
Leche La Serenísima Zero Lactosa 1 L|2450
Leche Sancor Clásica sachet 1 L|1450
Leche Ilolay Entera larga vida 1 L|1800
Leche chocolatada Cindor 1 L|2900
Leche chocolatada Cindor 200 ml|900
Yogur bebible La Serenísima Frutilla 1 L|2600
Yogur bebible Ser Vainilla 1 L|2900
Yogur firme La Serenísima Vainilla 190 g|1100
Yogur con cereales Yogurísimo 163 g|1500
Yogur Griego Ser natural 160 g|1600
Yogur Danone bebible Durazno 900 g|2500
Postre Serenito Chocolate 120 g|1200
Postre Danette Dulce de leche 95 g|1100
Manteca La Serenísima 200 g|3100
Manteca La Serenísima 100 g|1700
Manteca Sancor 200 g|2900
Crema de leche La Serenísima 200 ml|2400
Crema de leche La Serenísima 350 ml|3900
Queso crema Casancrem 290 g|2900
Queso crema Mendicrim 290 g|2500
Queso crema Finlandia 180 g|3400
Ricota La Serenísima 500 g|2700
Dulce de leche La Serenísima Clásico 400 g|2900
Dulce de leche Sancor 400 g|2700
Dulce de leche Chimbote 400 g|3100
Dulce de leche La Serenísima repostero 1 kg|6500
Queso rallado La Serenísima 150 g|3600
Queso rallado Sancor 40 g|1200
Queso Port Salut La Serenísima horma kg|11900|kg
Queso Cremoso Punta del Agua kg|9800|kg
Queso Mar del Plata Sancor kg|12900|kg
Queso en fetas Tybo La Serenísima 160 g|3900
Mozzarella La Paulina kg|9900|kg
Huevos blancos maple x 30|7500
Huevos color x 12|3400
Huevos blancos x 6|1800
Margarina Danica 200 g|1700
"""),
    'FIA': ('Fiambrería', '21.00', 25, 1.30, 1.55, ['Fiambres Don Ernesto'], """
Jamón cocido Paladini kg|13900|kg
Jamón cocido Cagnoli kg|15900|kg
Jamón cocido Fela kg|12500|kg
Jamón crudo Serrano Cagnoli kg|29900|kg
Paleta cocida Paladini kg|8900|kg
Salame Milán Paladini kg|17900|kg
Salamín picado fino Cagnoli kg|19900|kg
Mortadela Paladini kg|7900|kg
Bondiola curada Cagnoli kg|24900|kg
Lomito ahumado Fela kg|21900|kg
Queso Pategrás Sancor kg|15900|kg
Queso Reggianito La Serenísima kg|17900|kg
Queso Sardo Tregar kg|14900|kg
Queso Provolone Punta del Agua kg|16900|kg
Queso Azul Santa Rosa kg|15900|kg
Queso Holanda Ilolay kg|13500|kg
Queso Gouda La Paulina kg|14500|kg
Queso Fontina Tregar kg|14900|kg
Salchichas Paty Viena x 6|2300
Salchichas Vienissima x 12|3900
Salchichas Swift x 6|1900
Hamburguesas Paty Clásicas x 4|5300
Hamburguesas Swift x 4|4200
Hamburguesas Granja del Sol de pollo x 4|4400
Aceitunas verdes Nucete 200 g|2600
Aceitunas negras Nucete 200 g|2900
Pickles mixtos Arcor 330 g|1900
Matambre de cerdo arrollado kg|14900|kg
Pastrón Fela kg|23900|kg
Leberwurst Calchaquí 250 g|2100
"""),
    'CAR': ('Carnicería y Pollería', '10.50', 5, 1.25, 1.40, ['Frigorífico El Bovino', 'Avícola La Granja'], """
Asado de novillo kg|12900|kg
Vacío kg|13900|kg
Matambre vacuno kg|13500|kg
Bife de chorizo kg|16900|kg
Bife ancho kg|14900|kg
Nalga kg|15900|kg
Cuadrada kg|14500|kg
Peceto kg|17500|kg
Paleta kg|11900|kg
Roast beef kg|10900|kg
Carne picada común kg|7900|kg
Carne picada especial kg|9900|kg
Osobuco kg|6900|kg
Entraña kg|18900|kg
Chorizo puro cerdo kg|8900|kg
Morcilla kg|6500|kg
Bondiola de cerdo kg|10900|kg
Pechito de cerdo kg|9500|kg
Milanesa de nalga kg|15900|kg
Pollo entero kg|3900|kg
Pechuga de pollo kg|6900|kg
Pata y muslo de pollo kg|4500|kg
Alitas de pollo kg|3500|kg
Milanesa de pollo kg|8900|kg
Suprema de pollo kg|9900|kg
"""),
    'VER': ('Verdulería y Frutas', '10.50', 7, 1.35, 1.70, ['Mercado Central - Puesto 214'], """
Papa negra kg|1200|kg
Papa blanca kg|1100|kg
Batata kg|1600|kg
Cebolla kg|1100|kg
Cebolla morada kg|1600|kg
Ajo cabeza|450
Tomate redondo kg|2600|kg
Tomate perita kg|2400|kg
Lechuga criolla kg|3200|kg
Zanahoria kg|1300|kg
Zapallo anco kg|1400|kg
Zapallito redondo kg|2200|kg
Berenjena kg|2600|kg
Morrón rojo kg|5500|kg
Morrón verde kg|3900|kg
Choclo unidad|700
Espinaca atado|1500
Acelga atado|1300
Brócoli unidad|2200
Pepino kg|2400|kg
Remolacha kg|1500|kg
Puerro unidad|900
Verdeo atado|800
Perejil atado|600
Limón kg|2200|kg
Naranja de jugo kg|1500|kg
Mandarina kg|1900|kg
Manzana roja kg|2900|kg
Manzana verde kg|3100|kg
Pera kg|2600|kg
Banana Ecuador kg|2500|kg
Frutilla 500 g|3900
Uva blanca kg|4500|kg
Durazno kg|3900|kg
Palta Hass unidad|1900
"""),
    'PAN': ('Panadería', '10.50', 4, 1.35, 1.70, ['Panificadora San Cayetano', 'Distribuidora Maxiconsumo'], """
Pan francés kg|3200|kg
Pan flauta kg|3400|kg
Pan de campo kg|4800|kg
Pan de salvado kg|4500|kg
Facturas surtidas docena|6500|paquete
Medialunas de manteca docena|7500|paquete
Bizcochitos de grasa kg|7900|kg
Prepizza x 2|2600|paquete
Tapas para empanadas La Salteña x 12|2100|paquete
Tapas para tarta La Salteña x 2|2300|paquete
Pan lactal Bimbo blanco 600 g|4100
Pan lactal Fargo integral 550 g|3900
Pan de hamburguesa Fargo x 4|2400
Pan de pancho Bimbo x 6|2200
Budín Bimbo Marmolado 215 g|1900
Alfajor de maicena kg|9900|kg
Pan dulce Bauducco 500 g|5900
Grisines Grisin 140 g|1500
Tostadas de gluten Fargo 200 g|1900
Pan árabe x 4|1600|paquete
"""),
    'GOL': ('Golosinas y Snacks', '21.00', 0, 1.35, 1.60, ['Golosinas Dulce Mundo'], """
Alfajor Jorgito chocolate|900
Alfajor Jorgito blanco|900
Alfajor Guaymallén chocolate|500
Alfajor Guaymallén blanco|500
Alfajor Havanna chocolate|2900
Alfajor Cachafaz chocolate|2300
Alfajor Fantoche triple|1300
Alfajor Milka Mousse|1500
Alfajor Capitán del Espacio|1200
Alfajor Terrabusi triple|1500
Alfajor Bon o Bon triple|1300
Chocolate Milka Leger 45 g|1900
Chocolate Águila 150 g|3900
Chocolate Cofler Block 110 g|3500
Chocolate Shot 35 g|1400
Chocolate Kinder Bueno 43 g|2200
Bon o Bon unidad|450
Mantecol 110 g|2900
Turrón Arcor 25 g|450
Chicle Beldent menta|850
Chicle Topline 7|900
Caramelos Sugus confitados 20 g|500
Pastillas Halls Mentol|800
Pastillas Tic Tac menta|900
Gomitas Mogul Frutales 30 g|700
Chupetín Pico Dulce|350
Papas fritas Lay's clásicas 85 g|2400
Papas fritas Pringles Original 124 g|4900
Papas fritas Lay's Acanaladas 85 g|2400
Papas fritas Kryzpo 130 g|3500
Chizitos Cheetos 72 g|1700
Palitos Pep 110 g|1500
Doritos queso 77 g|2500
Maní salado Pehuamar 120 g|1600
Mix de frutos secos Grandiet 100 g|3300
Pochoclo Pop Corn Act II manteca 85 g|1200
Turrón de maní Georgalos 100 g|1300
Barrita de cereal Cereal Mix Frutilla|700
Galletitas Toddy chips 126 g|1900
Obleas Bon o Bon 117 g|1300
Chocolate Block Cofler 38 g|1500
Rocklets Arcor 40 g|1100
Confites Lentejas Arcor 40 g|900
Caramelos Media Hora 1 kg|7900
Huevo Kinder Sorpresa|2900
Alfajor Oreo triple|1300
Galletitas Pepitos 357 g|3900
Turrón Georgalos de maní 25 g|350
Palito de la selva x 3|600
Chocolatín Jack|1100
"""),
    'LIM': ('Limpieza', '21.00', 0, 1.30, 1.50, ['Química Limpia SRL', 'Distribuidora Maxiconsumo'], """
Lavandina Ayudín 2 L|1900
Lavandina Ayudín 1 L|1100
Lavandina Ayudín en gel 700 ml|1800
Detergente Magistral Limón 750 ml|3500
Detergente Magistral Ultra 300 ml|1700
Detergente Cif Active Gel 500 ml|2300
Detergente Ala Limón 500 ml|1500
Jabón líquido Skip Bio 3 L|13900
Jabón líquido Ala Matic 3 L|10900
Jabón en polvo Ariel 800 g|5900
Jabón en polvo Drive 800 g|3900
Jabón en pan Federal 200 g|1100
Suavizante Vivere Clásico 900 ml|2900
Suavizante Comfort Concentrado 500 ml|2800
Limpiador Cif Crema 750 ml|3300
Limpiador Mr. Músculo Cocina 500 ml|3900
Limpiador Poett Lavanda 900 ml|2100
Limpiador Procenex Lavanda 900 ml|1700
Desodorante de ambiente Glade Lavanda 360 ml|3100
Insecticida Raid Mata Moscas y Mosquitos 360 ml|5300
Espiral Fuyí x 12|1700
Lustramuebles Blem 360 ml|4300
Limpiavidrios Mr. Músculo 500 ml|3500
Desinfectante Lysoft 360 ml|4800
Esponja Mortimer multiuso|900
Esponja de acero Virulana x 10|1200
Rejilla Mortimer|1100
Trapo de piso gris|1300
Paño amarillo Vileda x 3|2300
Bolsas de residuo Aurora 50 x 70 x 10|1500
Bolsas de residuo consorcio 60 x 90 x 10|2400
Escoba Selecta|4900
Secador de piso 40 cm|4200
Balde 10 L|3500
Guantes de látex Mapa talle M|2100
Papel higiénico Higienol x 4 30 m|2900
Papel higiénico Elite Doble hoja x 4|3900
Rollo de cocina Sussex x 3|3300
Servilletas Elite x 70|1100
Pañuelos descartables Carilina x 6|1100
"""),
    'PER': ('Perfumería e Higiene', '21.00', 0, 1.30, 1.55, ['Perfumería Mayorista Aroma'], """
Shampoo Sedal Ceramidas 340 ml|4300
Shampoo Pantene Restauración 400 ml|6200
Shampoo Head & Shoulders 375 ml|6900
Shampoo Dove Reconstrucción 400 ml|5600
Shampoo Plusbelle Familiar 1 L|3900
Acondicionador Sedal Ceramidas 340 ml|4300
Acondicionador Pantene 400 ml|6200
Acondicionador Dove 400 ml|5600
Crema de enjuague Plusbelle 1 L|3900
Jabón de tocador Dove 90 g|1700
Jabón de tocador Rexona 125 g|1100
Jabón de tocador Lux 125 g|950
Jabón líquido Dove 220 ml|3900
Desodorante Rexona Men aerosol 150 ml|3900
Desodorante Rexona Women aerosol 150 ml|3900
Desodorante Axe Black 150 ml|4300
Desodorante Dove Original 150 ml|4100
Desodorante Nivea Men roll-on 50 ml|3600
Pasta dental Colgate Triple Acción 90 g|2300
Pasta dental Colgate Total 12 90 g|4300
Pasta dental Oral-B Pro Salud 90 g|2900
Cepillo dental Colgate Twister|1700
Cepillo dental Oral-B Indicator|2100
Enjuague bucal Listerine Cool Mint 500 ml|6900
Hilo dental Oral-B 25 m|3200
Afeitadora Gillette Prestobarba 3 x 2|3900
Espuma de afeitar Gillette 200 ml|5300
Toallitas femeninas Always x 8|2100
Toallitas femeninas Lady Soft x 8|1500
Protectores diarios Carefree x 20|2400
Tampones OB medio x 10|4300
Pañales Pampers Confort Sec G x 32|19900
Pañales Huggies Natural Care G x 36|22900
Pañales Babysec G x 40|15900
Toallitas húmedas Huggies x 48|2900
Algodón Estrella 70 g|1300
Hisopos Johnson's x 75|1300
Crema Nivea lata 150 ml|4500
Crema de manos Dove 75 ml|2900
Protector solar Dermaglós FPS 50 200 ml|21900
Repelente Off! aerosol 170 ml|6900
Alcohol en gel Espadol 250 ml|2900
Alcohol etílico Purocol 500 ml|2300
Agua oxigenada 10 vol 250 ml|1100
Curitas Band-Aid x 20|1900
"""),
    'CON': ('Congelados', '21.00', 180, 1.28, 1.45, ['Congelados del Sur'], """
Papas noisette McCain 1 kg|5900
Papas bastón McCain 720 g|4600
Patitas de pollo Granja del Sol x 12|5200
Medallones de pollo Granja del Sol x 4|3900
Bocaditos de pollo Swift 400 g|4300
Nuggets de pollo Sadia 300 g|4600
Milanesas de soja Granja del Sol x 4|3500
Hamburguesas de carne Paty x 8|9900
Pizza congelada Sibarita Muzzarella|5300
Empanadas congeladas Granja del Sol Carne x 6|5900
Espinaca congelada Granja del Sol 500 g|2600
Mix de vegetales McCain 500 g|3300
Arvejas congeladas McCain 300 g|2200
Helado Frigor Dulce de leche 1 kg|8900
Helado Grido Tentación 1 kg|6900
Palito helado Frigor Torpedo|1200
Bombón helado Frigor Bombón Escocés|1500
Hielo en cubitos 2 kg|1500
Filet de merluza rebozado Mar Argentino 400 g|6900
Kanikama Mar del Sur 250 g|3900
"""),
    'MAS': ('Mascotas', '21.00', 0, 1.25, 1.40, ['Alimentos Balanceados Mascota Feliz'], """
Alimento perro adulto Dog Chow 3 kg|14900
Alimento perro adulto Pedigree 3 kg|13900
Alimento perro cachorro Dog Chow 3 kg|16500
Alimento perro Excellent adulto 3 kg|21900
Alimento gato Cat Chow adultos 1 kg|7900
Alimento gato Whiskas adultos 1 kg|6900
Alimento gato Gati 1 kg|5300
Alimento húmedo Whiskas pouch 85 g|1100
Alimento húmedo Pedigree pouch 100 g|1100
Piedras sanitarias Cat's Pride 4 kg|4900
Alimento balanceado suelto perro kg|3900|kg
Alimento balanceado suelto gato kg|4500|kg
"""),
    'BAZ': ('Bazar y Descartables', '21.00', 0, 1.35, 1.65, ['Bazar y Descartables Once'], """
Vasos plásticos descartables x 50|2300
Platos plásticos descartables x 20|2600
Cubiertos descartables x 50|2300
Bandejas de telgopor N° 103 x 100|6900
Papel aluminio Rendimax 5 m|2900
Film adherente Rendimax 15 m|2500
Bolsas camiseta 40 x 50 x 100|4900
Rollo de bolsas de arranque 20 x 30|2900
Servilletas de papel x 100|1500
Encendedor Bic Maxi|1900
Fósforos Tres Patitos x 220|900
Pilas Duracell AA x 2|4600
Pilas Energizer AAA x 2|4300
Lamparita LED Philips 9 W|2900
Carbón vegetal 4 kg|6500
Leña de quebracho 10 kg|7900
Velas blancas x 6|1500
Cinta de embalar transparente 48 mm|1900
"""),
}

# Rotación relativa por rubro (qué tan seguido aparece en un ticket)
ROTATION = {
    'ALM': 1.0, 'BSA': 1.5, 'BCA': 0.9, 'LAC': 1.7, 'FIA': 1.2, 'CAR': 1.2, 'VER': 1.3,
    'PAN': 1.8, 'GOL': 1.3, 'LIM': 0.7, 'PER': 0.5, 'CON': 0.5, 'MAS': 0.3, 'BAZ': 0.3,
}

# Rubros que compra PedidosYa (dark store) para sus pedidos del día
PEDIDOSYA_CATEGORIES = ['BSA', 'BCA', 'GOL', 'ALM', 'LAC', 'CON', 'LIM', 'PER']

FIRST_NAMES = ['María', 'Juan', 'Lucía', 'Carlos', 'Sofía', 'Martín', 'Valentina', 'Diego', 'Camila', 'Pablo',
               'Florencia', 'Javier', 'Agustina', 'Nicolás', 'Paula', 'Federico', 'Romina', 'Gustavo', 'Natalia',
               'Hernán', 'Carolina', 'Sebastián', 'Mariana', 'Leandro', 'Gabriela', 'Matías', 'Silvina', 'Ezequiel']
LAST_NAMES = ['González', 'Rodríguez', 'Gómez', 'Fernández', 'López', 'Díaz', 'Martínez', 'Pérez', 'García',
              'Sánchez', 'Romero', 'Sosa', 'Álvarez', 'Torres', 'Ruiz', 'Ramírez', 'Flores', 'Benítez', 'Acosta',
              'Medina', 'Herrera', 'Aguirre', 'Pereyra', 'Gutiérrez', 'Giménez', 'Molina', 'Silva', 'Castro']
STREETS = ['Av. Rivadavia', 'Belgrano', 'San Martín', 'Mitre', 'Sarmiento', 'Moreno', 'Av. de Mayo', 'Alsina',
           'Lavalle', 'Pueyrredón', 'Av. Gaona', 'Yatay', 'Rosales', 'French', 'Las Heras']

COMERCIOS = [
    # (nombre, CUIT, lista de precios, límite)
    ('Rotisería La Esquina', '30-71234567-1', 'gastro', 600000),
    ('Bar El Trébol', '30-71555222-4', 'gastro', 500000),
    ('Kiosco Lucas', '20-28777666-3', 'mayorista', 400000),
    ('Pizzería Don Nicola', '30-70999888-2', 'gastro', 800000),
]


def parse(block):
    for line in block.strip().splitlines():
        parts = line.split('|')
        yield parts[0].strip(), int(parts[1]), (parts[2] if len(parts) > 2 else 'unidad')
