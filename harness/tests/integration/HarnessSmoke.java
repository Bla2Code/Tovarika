import static org.assertj.core.api.Assertions.assertThat;

import com.tovarika.tech.templates.TemplateCategoryView;
import com.tovarika.tech.templates.TemplateService;
import com.tovarika.tech.templates.TemplateView;
import java.nio.file.Path;
import java.time.Clock;
import liquibase.Contexts;
import liquibase.LabelExpression;
import liquibase.Liquibase;
import liquibase.database.DatabaseFactory;
import liquibase.database.jvm.JdbcConnection;
import liquibase.resource.DirectoryResourceAccessor;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.SingleConnectionDataSource;
import org.testcontainers.postgresql.PostgreSQLContainer;

/** Exercise the real catalog service on an isolated migration tree and disposable PostgreSQL. */
public final class HarnessSmoke {
    public static void main(String[] args) throws Exception {
        try (var postgres = new PostgreSQLContainer("postgres:18-alpine")) {
            postgres.start();
            try (var connection = postgres.createConnection("");
                 var files = new DirectoryResourceAccessor(Path.of(args[0]));
                 var liquibase = new Liquibase("db/changelog/db.changelog-master.yaml", files,
                         DatabaseFactory.getInstance().findCorrectDatabaseImplementation(new JdbcConnection(connection)))) {
                var jdbc = new JdbcTemplate(new SingleConnectionDataSource(connection, true));
                var catalog = new TemplateService(jdbc, Clock.systemUTC());
                var contexts = new Contexts();
                var labels = new LabelExpression();
                var changes = liquibase.listUnrunChangeSets(contexts, labels);
                liquibase.update(changes.size() - 2, contexts, labels);

                // Keep the scenario valid once the main catalog starts shipping shoe templates.
                jdbc.update("UPDATE templates SET hidden = true WHERE category_id = 'cat_shoes'");
                connection.commit();
                var before = catalog.categories();
                var shoes = new TemplateCategoryView("cat_shoes", "Обувь");
                assertThat(before).doesNotContain(shoes);
                assertThat(catalog.list(null, shoes.id(), null, false, null, 20).items()).isEmpty();

                liquibase.update(contexts, labels);
                liquibase.update(contexts, labels);
                assertThat(catalog.categories()).containsAll(before).contains(shoes).hasSize(before.size() + 1);
                assertThat(catalog.list(null, shoes.id(), null, false, null, 20).items())
                        .extracting(TemplateView::id).containsExactly(args[1]);
                var template = catalog.generationTemplate(args[1]).orElseThrow();
                assertThat(template.hasReference()).isTrue();
                assertThat(template.referenceStorageKey()).isEqualTo(args[2]);
                assertThat(template.referenceMediaType()).isEqualTo("image/webp");
                assertThat(jdbc.queryForList("""
                        SELECT position FROM template_card_variants WHERE template_id = ? ORDER BY position
                        """, Integer.class, args[1])).containsExactly(1, 2, 3, 4, 5, 6, 7, 8, 9, 10);
            }
        }
    }
}
